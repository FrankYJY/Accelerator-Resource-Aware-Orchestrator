from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..types import ResourceDemand


@dataclass
class Reservation:
    task_id: str
    device_id: str
    host_bytes: int
    vram_bytes: int
    forced: bool = False
    overcommitted: bool = False
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "device_id": self.device_id,
            "host_bytes": int(self.host_bytes),
            "vram_bytes": int(self.vram_bytes),
            "forced": bool(self.forced),
            "overcommitted": bool(self.overcommitted),
            "created_at": self.created_at,
        }


class ResourceLedger:
    """Global reservation ledger for running tasks.

    Reservations are held for the whole task lifetime, regardless of current
    actual usage, and released only on task finalization. A forced reservation
    may exceed capacity; it is marked overcommitted so normal admissions wait.
    """

    def __init__(self) -> None:
        self._reservations: dict[str, Reservation] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    @property
    def host_reserved(self) -> int:
        with self._lock:
            return sum(item.host_bytes for item in self._reservations.values())

    def vram_reserved(self, device_id: str) -> int:
        with self._lock:
            return sum(
                item.vram_bytes
                for item in self._reservations.values()
                if item.device_id == device_id
            )

    def is_overcommitted(self) -> bool:
        with self._lock:
            return any(item.overcommitted for item in self._reservations.values())

    def can_acquire(
        self,
        *,
        task_id: str,
        device_id: str,
        demand: ResourceDemand,
        host_capacity: int,
        vram_capacity: int,
    ) -> bool:
        with self._lock:
            if task_id in self._reservations:
                return False
            host = int(demand.host_mem_bytes)
            vram = int(demand.vram_bytes) if vram_capacity > 0 else 0
            return (
                self.host_reserved + host <= int(host_capacity)
                and self.vram_reserved(device_id) + vram <= int(vram_capacity)
            )

    def try_acquire(
        self,
        *,
        task_id: str,
        device_id: str,
        demand: ResourceDemand,
        host_capacity: int,
        vram_capacity: int,
        force: bool = False,
    ) -> tuple[bool, bool]:
        """Reserve resources.

        Returns ``(acquired, overcommitted)``. With ``force=True`` an
        over-capacity reservation is accepted and marked overcommitted.
        """
        with self._lock:
            if task_id in self._reservations:
                return False, False
            host = int(demand.host_mem_bytes)
            vram = int(demand.vram_bytes) if vram_capacity > 0 else 0
            fits = (
                self.host_reserved + host <= int(host_capacity)
                and self.vram_reserved(device_id) + vram <= int(vram_capacity)
            )
            if not fits and not force:
                return False, False
            self._reservations[task_id] = Reservation(
                task_id=task_id,
                device_id=device_id,
                host_bytes=host,
                vram_bytes=vram,
                forced=bool(force),
                overcommitted=not fits,
            )
            return True, not fits

    def raise_observed(
        self,
        task_id: str,
        *,
        host_bytes: int | None = None,
        vram_bytes: int | None = None,
    ) -> None:
        """Raise a reservation to an observed peak; never lower it."""
        with self._lock:
            item = self._reservations.get(task_id)
            if item is None:
                return
            if host_bytes is not None:
                item.host_bytes = max(item.host_bytes, max(0, int(host_bytes)))
            if vram_bytes is not None:
                item.vram_bytes = max(item.vram_bytes, max(0, int(vram_bytes)))

    def release(self, task_id: str) -> bool:
        """Release a reservation; idempotent."""
        with self._lock:
            return self._reservations.pop(task_id, None) is not None

    # ------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            items = [item.to_dict() for item in self._reservations.values()]
        by_device: dict[str, int] = {}
        for item in items:
            by_device[item["device_id"]] = (
                by_device.get(item["device_id"], 0) + int(item["vram_bytes"])
            )
        return {
            "host_reserved_bytes": sum(int(item["host_bytes"]) for item in items),
            "vram_reserved_bytes": by_device,
            "overcommitted": self.is_overcommitted(),
            "reservations": items,
        }
