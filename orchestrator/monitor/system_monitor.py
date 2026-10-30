from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from ..types import DeviceInfo
from ..utils import ensure_dir
from .files import JsonlWriter
from .gpu import GpuBackend


class SystemMonitor(threading.Thread):
    """Sample host and device-level resources.

    This is the only system-wide sampler. Per-task samples are produced by
    TaskMonitor inside each Runner; there is deliberately no second global
    per-task monitor.
    """

    def __init__(
        self,
        *,
        monitor_dir: str | Path,
        gpu: GpuBackend | None = None,
        configured_devices: list[DeviceInfo] | None = None,
        interval_s: float = 1.0,
        flush_every_samples: int = 5,
    ) -> None:
        super().__init__(name="system-monitor", daemon=True)
        self.monitor_dir = ensure_dir(monitor_dir)
        self.path = self.monitor_dir / "system.jsonl"
        self.gpu = gpu
        self.configured_devices = configured_devices or []
        self.interval_s = max(0.1, float(interval_s))
        self.flush_every_samples = max(1, int(flush_every_samples))
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._latest: dict[str, Any] | None = None
        self._writer: JsonlWriter | None = None

    def stop(self) -> None:
        self._stop_event.set()

    def latest(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._latest) if self._latest is not None else None

    def run(self) -> None:
        import psutil

        self._writer = JsonlWriter(self.path, flush_every=self.flush_every_samples)
        psutil.cpu_percent(interval=None)  # prime the counter
        try:
            while not self._stop_event.is_set():
                record = self.sample()
                with self._lock:
                    self._latest = record
                if self._writer is not None:
                    self._writer.write(record)
                self._stop_event.wait(self.interval_s)
        finally:
            if self._writer is not None:
                self._writer.close()

    def sample(self) -> dict[str, Any]:
        import psutil

        vm = psutil.virtual_memory()
        cpu = float(psutil.cpu_percent(interval=None))
        devices: list[dict[str, Any]] = []
        if self.gpu is not None and self.gpu.available:
            devices = self.gpu.device_stats()
        else:
            for d in self.configured_devices:
                item = d.to_dict()
                item["used_vram_bytes"] = 0
                item["utilization"] = None
                devices.append(item)
        return {
            "ts": time.time(),
            "host_total_bytes": int(vm.total),
            "host_available_bytes": int(vm.available),
            "host_used_bytes": int(vm.total - vm.available),
            "host_cpu_percent": cpu,
            "devices": devices,
        }
