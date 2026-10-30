from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

from ..types import DeviceInfo
from ..utils import atomic_write_json, ensure_dir, percentile
from .files import JsonlWriter
from .gpu import GpuBackend

logger = logging.getLogger(__name__)


class TaskMonitor(threading.Thread):
    """Sample one task's process tree and write per-task resource files."""

    def __init__(
        self,
        *,
        root_pid: int,
        workdir: str | Path,
        task_id: str,
        trial_id: str | None = None,
        family: str = "default",
        config_hash: str = "",
        device: DeviceInfo | None = None,
        gpu: GpuBackend | None = None,
        interval_s: float = 1.0,
        flush_every_samples: int = 5,
    ) -> None:
        super().__init__(name=f"task-monitor-{task_id}", daemon=True)
        self.root_pid = int(root_pid)
        self.workdir = Path(workdir)
        self.task_id = task_id
        self.trial_id = trial_id
        self.family = family
        self.config_hash = config_hash
        self.device = device
        self.gpu = gpu
        self.interval_s = max(0.1, float(interval_s))
        self.flush_every_samples = max(1, int(flush_every_samples))

        self.monitor_dir = ensure_dir(self.workdir / "resource_monitor")
        self.samples_path = self.monitor_dir / "samples.jsonl"
        self.summary_path = self.monitor_dir / "summary.json"
        self.meta_path = self.monitor_dir / "meta.json"

        self._stop_event = threading.Event()
        self._samples: list[dict[str, Any]] = []
        self._writer: JsonlWriter | None = None
        self._last_cpu_ts: float | None = None
        self._last_cpu_seconds: float | None = None
        self.summary: dict[str, Any] = {}
        self.started_at: float | None = None
        self.ended_at: float | None = None

    # ------------------------------------------------------------------
    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        self.started_at = time.time()
        atomic_write_json(
            self.meta_path,
            {
                "task_id": self.task_id,
                "trial_id": self.trial_id,
                "family": self.family,
                "config_hash": self.config_hash,
                "device_id": self.device.device_id if self.device else None,
                "device_name": self.device.name if self.device else None,
                "root_pid": self.root_pid,
                "started_at": self.started_at,
                "ended_at": None,
                "status": "running",
                "error_type": None,
            },
        )
        self._writer = JsonlWriter(self.samples_path, flush_every=self.flush_every_samples)
        try:
            while not self._stop_event.is_set():
                sample = self.sample()
                self._samples.append(sample)
                if self._writer is not None:
                    self._writer.write(sample)
                self._stop_event.wait(self.interval_s)
        finally:
            try:
                sample = self.sample()
                self._samples.append(sample)
                if self._writer is not None:
                    self._writer.write(sample)
            except Exception:
                pass
            if self._writer is not None:
                self._writer.close()
            self.ended_at = time.time()
            self.summary = self._build_summary()
            atomic_write_json(self.summary_path, self.summary)

    # ------------------------------------------------------------------
    def _tree_pids(self) -> list[int]:
        try:
            import psutil

            proc = psutil.Process(self.root_pid)
            children = proc.children(recursive=True)
            return [self.root_pid] + [c.pid for c in children]
        except Exception:
            return []

    def sample(self) -> dict[str, Any]:
        import psutil

        ts = time.time()
        pids = self._tree_pids()
        rss = 0
        cpu_seconds = 0.0
        num_processes = 0
        for pid in pids:
            try:
                proc = psutil.Process(pid)
                info = proc.memory_info()
                rss += int(info.rss)
                times = proc.cpu_times()
                cpu_seconds += float(times.user) + float(times.system)
                num_processes += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        cpu_percent = 0.0
        if self._last_cpu_ts is not None and self._last_cpu_seconds is not None:
            dt = ts - self._last_cpu_ts
            if dt > 0:
                cpu_percent = max(0.0, (cpu_seconds - self._last_cpu_seconds) / dt * 100.0)
        self._last_cpu_ts = ts
        self._last_cpu_seconds = cpu_seconds

        vram = 0
        if self.gpu is not None and self.device is not None and self.device.kind == "cuda":
            try:
                proc_mem = self.gpu.process_memory(self.device.device_id)
                vram = sum(proc_mem.get(pid, 0) for pid in pids)
            except Exception:
                vram = 0

        return {
            "ts": ts,
            "host_rss_bytes": int(rss),
            "host_cpu_percent": float(cpu_percent),
            "vram_bytes": int(vram),
            "num_processes": int(num_processes),
            "pids": pids,
        }

    def _build_summary(self) -> dict[str, Any]:
        def stats(key: str) -> dict[str, float]:
            values = [float(s.get(key, 0) or 0) for s in self._samples]
            if not values:
                return {"peak": 0.0, "mean": 0.0, "p95": 0.0, "p99": 0.0, "last": 0.0}
            return {
                "peak": max(values),
                "mean": sum(values) / len(values),
                "p95": percentile(values, 0.95),
                "p99": percentile(values, 0.99),
                "last": values[-1],
            }

        started = self.started_at or (self._samples[0]["ts"] if self._samples else None)
        ended = self.ended_at or (self._samples[-1]["ts"] if self._samples else None)
        duration = (ended - started) if started and ended else None
        return {
            "task_id": self.task_id,
            "trial_id": self.trial_id,
            "family": self.family,
            "config_hash": self.config_hash,
            "device_id": self.device.device_id if self.device else None,
            "device_name": self.device.name if self.device else None,
            "started_at": started,
            "ended_at": ended,
            "duration_s": duration,
            "sample_count": len(self._samples),
            "host_rss_bytes": stats("host_rss_bytes"),
            "host_cpu_percent": stats("host_cpu_percent"),
            "vram_bytes": stats("vram_bytes"),
            "num_processes": stats("num_processes"),
        }
