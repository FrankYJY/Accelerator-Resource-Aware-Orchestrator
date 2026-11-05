from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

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
        placement_policy: str = "least_loaded",
    ) -> None:
        if placement_policy not in POLICY_REGISTRY:
            allowed = ", ".join(sorted(POLICY_REGISTRY))
            raise ValueError(f"unknown placement_policy={placement_policy!r}; use one of: {allowed}")
        self.devices: dict[str, DeviceInfo] = {d.device_id: d for d in devices}
        self.host_total_bytes = int(host_total_bytes)
        self.host_available_bytes = int(host_available_bytes)
        self.host_reserve_bytes = int(host_reserve_bytes)
        self.has_vram_devices = any(int(d.total_vram_bytes) > 0 for d in devices)
        self.last_snapshot_ts: float | None = None
        self.placement_policy = str(placement_policy)
        self._rr_cursor = 0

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
        eligible: Callable[[DeviceInfo], bool] | None = None,
        reserved_free: dict[str, int] | None = None,
    ) -> str | None:
        """Choose one fitting device according to ``placement_policy``.

        Admission checks (free VRAM and host reserve) are unchanged; the
        policy only decides among devices that already fit. ``eligible`` is
        an additional reservation-ledger filter; ``reserved_free`` lets
        load-aware policies rank by post-reservation free capacity.
        """
        running = list(running)
        candidates: list[tuple[DeviceInfo, int]] = []
        for device in self.devices.values():
            if eligible is not None and not eligible(device):
                continue
            if self.can_place_now(demand, device.device_id, running, host_extra=host_extra):
                free = self.free_now(device.device_id, running)
                if reserved_free is not None:
                    free = min(free, int(reserved_free.get(device.device_id, free)))
                candidates.append((device, free))
        if not candidates:
            return None
        return POLICY_REGISTRY[self.placement_policy](self, candidates)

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


PlacementPolicy = Callable[
    ["AdmissionController", list[tuple[DeviceInfo, int]]], str
]


def _least_loaded(
    controller: AdmissionController,
    candidates: list[tuple[DeviceInfo, int]],
) -> str:
    # Most free VRAM first. free_now uses measured NVML usage as a floor and
    # reserves running-task estimates, so tasks distribute before the next
    # system sample arrives. Tie by configured device index.
    device, _ = max(candidates, key=lambda item: (item[1], -item[0].index))
    return device.device_id


def _best_fit(
    controller: AdmissionController,
    candidates: list[tuple[DeviceInfo, int]],
) -> str:
    # Smallest free VRAM that still fits; tie by configured device index.
    device, _ = min(candidates, key=lambda item: (item[1], item[0].index))
    return device.device_id


def _first_fit(
    controller: AdmissionController,
    candidates: list[tuple[DeviceInfo, int]],
) -> str:
    # "First" means lowest device index that fits, independent of config
    # insertion order, so the result is deterministic.
    device, _ = min(candidates, key=lambda item: item[0].index)
    return device.device_id


def _round_robin(
    controller: AdmissionController,
    candidates: list[tuple[DeviceInfo, int]],
) -> str:
    devices = list(controller.devices.values())
    candidate_ids = {device.device_id for device, _ in candidates}
    start = controller._rr_cursor % len(devices)
    for offset in range(len(devices)):
        index = (start + offset) % len(devices)
        device = devices[index]
        if device.device_id in candidate_ids:
            controller._rr_cursor = (index + 1) % len(devices)
            return device.device_id
    return candidates[0][0].device_id


def _by_utilization(
    controller: AdmissionController,
    candidates: list[tuple[DeviceInfo, int]],
) -> str:
    known = [
        (device, free)
        for device, free in candidates
        if device.utilization is not None
    ]
    if not known:
        # No NVML utilization data: least_loaded is the safest deterministic
        # fallback rather than pinning everything to device index 0.
        return _least_loaded(controller, candidates)
    device, _ = min(known, key=lambda item: (float(item[0].utilization), item[0].index))
    return device.device_id


POLICY_REGISTRY: dict[str, PlacementPolicy] = {
    "least_loaded": _least_loaded,
    "best_fit": _best_fit,
    "first_fit": _first_fit,
    "round_robin": _round_robin,
    "by_utilization": _by_utilization,
}
