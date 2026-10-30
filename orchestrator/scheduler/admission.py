from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..types import DeviceInfo, ResourceDemand


@dataclass
class RunningAllocation:
    task_id: str
    device_id: str
    demand: ResourceDemand


class AdmissionController:
    """Pure admission / placement rules.

    The controller does not own queues or processes. It answers:
      * can this demand be placed on device d right now?
      * can the queue head eventually fit on at least one device?
      * which device should a task use?

    All VRAM values are bytes. host_reserve is a free-memory floor, NOT a
    per-task cap (see config.host_mem_reserve_bytes).
    """

    def __init__(
        self,
        *,
        devices: list[DeviceInfo],
        host_total_bytes: int,
        host_available_bytes: int,
        host_reserve_bytes: int,
    ) -> None:
        self.devices: dict[str, DeviceInfo] = {d.device_id: d for d in devices}
        self.host_total_bytes = int(host_total_bytes)
        self.host_available_bytes = int(host_available_bytes)
        self.host_reserve_bytes = int(host_reserve_bytes)
        self.has_vram_devices = any(int(d.total_vram_bytes) > 0 for d in devices)
        self.last_snapshot_ts: float | None = None

    # ------------------------------------------------------------------
    def update_system(self, snapshot: dict[str, Any] | None) -> None:
        if not snapshot:
            return
        self.last_snapshot_ts = float(snapshot.get("ts", time.time()))
        if "host_total_bytes" in snapshot:
            self.host_total_bytes = int(snapshot["host_total_bytes"])
        if "host_available_bytes" in snapshot:
            self.host_available_bytes = int(snapshot["host_available_bytes"])
        by_id = {str(d.get("device_id")): d for d in snapshot.get("devices", [])}
        for device_id, info in self.devices.items():
            data = by_id.get(device_id)
            if data is None:
                continue
            try:
                info.used_vram_bytes = int(data.get("used_vram_bytes", 0) or 0)
                if data.get("total_vram_bytes"):
                    info.total_vram_bytes = int(data["total_vram_bytes"])
                info.utilization = data.get("utilization")
            except (TypeError, ValueError):
                continue

    def update_host_only(self, total_bytes: int, available_bytes: int) -> None:
        self.host_total_bytes = int(total_bytes)
        self.host_available_bytes = int(available_bytes)

    # ------------------------------------------------------------------
    @staticmethod
    def _running_vram_on(device_id: str, running: Iterable[RunningAllocation]) -> int:
        return sum(r.demand.vram_bytes for r in running if r.device_id == device_id)

    @staticmethod
    def _running_host(running: Iterable[RunningAllocation]) -> int:
        return sum(r.demand.host_mem_bytes for r in running)

    def external_vram(self, device_id: str, running: Iterable[RunningAllocation]) -> int:
        info = self.devices.get(device_id)
        if info is None:
            return 0
        est = self._running_vram_on(device_id, running)
        return max(0, int(info.used_vram_bytes) - int(est))

    def free_now(self, device_id: str, running: Iterable[RunningAllocation]) -> int:
        info = self.devices.get(device_id)
        if info is None:
            return 0
        est = self._running_vram_on(device_id, running)
        used = max(int(info.used_vram_bytes), int(est))
        return max(0, int(info.total_vram_bytes) - used)

    def host_free_now(self) -> int:
        return max(0, self.host_available_bytes - self.host_reserve_bytes)

    def can_place_now(
        self,
        demand: ResourceDemand,
        device_id: str,
        running: Iterable[RunningAllocation],
        host_extra: int = 0,
    ) -> bool:
        if device_id not in self.devices:
            return False
        info = self.devices[device_id]
        # CPU pseudo-devices have no VRAM. On a CPU-only system the VRAM
        # estimate is irrelevant; on a mixed system do not put a VRAM-hungry
        # task on the CPU pseudo-device.
        if int(info.total_vram_bytes) > 0:
            if self.free_now(device_id, running) < int(demand.vram_bytes):
                return False
        elif self.has_vram_devices and int(demand.vram_bytes) > 0:
            return False
        if (
            self.host_available_bytes
            - int(host_extra)
            - int(demand.host_mem_bytes)
            < self.host_reserve_bytes
        ):
            return False
        return True

    def head_can_fit_eventually(
        self,
        head: ResourceDemand,
        running: Iterable[RunningAllocation],
        post_head_vram: dict[str, int],
        post_head_host: int,
    ) -> bool:
        """True if some device can host the head after current tasks finish.

        Current running tasks are assumed to finish; backfill tasks admitted
        while the head waits are counted in post_head_* because they may still
        be running when the head gets its chance.
        """
        running = list(running)
        for device_id, info in self.devices.items():
            external = self.external_vram(device_id, running)
            future = int(info.total_vram_bytes) - external - int(post_head_vram.get(device_id, 0))
            vram_ok = future >= int(head.vram_bytes)
            if int(info.total_vram_bytes) <= 0:
                # CPU pseudo-device: only host memory matters on a CPU-only
                # system; on a mixed system it cannot host VRAM demand.
                vram_ok = (not self.has_vram_devices) or int(head.vram_bytes) <= 0
            if vram_ok:
                host_future = (
                    self.host_available_bytes
                    + self._running_host(running)
                    - self.host_reserve_bytes
                    - int(post_head_host)
                )
                if host_future >= int(head.host_mem_bytes):
                    return True
        return False

    def never_fits(self, demand: ResourceDemand) -> bool:
        if not self.devices:
            return demand.host_mem_bytes > max(0, self.host_total_bytes - self.host_reserve_bytes)
        max_vram = max(int(d.total_vram_bytes) for d in self.devices.values())
        if max_vram > 0 and int(demand.vram_bytes) > max_vram:
            return True
        if int(demand.host_mem_bytes) > max(0, self.host_total_bytes - self.host_reserve_bytes):
            return True
        return False

    def choose_device(
        self,
        demand: ResourceDemand,
        running: Iterable[RunningAllocation],
        host_extra: int = 0,
    ) -> str | None:
        running = list(running)
        candidates: list[tuple[int, str]] = []
        for device_id in self.devices:
            if self.can_place_now(demand, device_id, running, host_extra=host_extra):
                candidates.append((self.free_now(device_id, running), device_id))
        if not candidates:
            return None
        # Best-fit: leave the largest contiguous free space as large as possible.
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    def snapshot(self, running: Iterable[RunningAllocation]) -> dict[str, Any]:
        running = list(running)
        devices = []
        for device_id, info in self.devices.items():
            devices.append(
                {
                    **info.to_dict(),
                    "external_vram_bytes": self.external_vram(device_id, running),
                    "free_vram_bytes": self.free_now(device_id, running),
                }
            )
        return {
            "host_total_bytes": self.host_total_bytes,
            "host_available_bytes": self.host_available_bytes,
            "host_reserve_bytes": self.host_reserve_bytes,
            "devices": devices,
        }
