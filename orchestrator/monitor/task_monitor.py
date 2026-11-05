from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

from ..scheduler.reservation import ResourceLedger
from ..types import DeviceInfo
from ..utils import atomic_write_json, ensure_dir, percentile
from .files import JsonlWriter
from .gpu import GpuBackend
from .pid_probe import VramAttributionState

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
        baseline_vram_bytes: int | None = None,
        vram_attribution: VramAttributionState | None = None,
        reservation_ledger: ResourceLedger | None = None,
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
        self.baseline_vram_bytes = baseline_vram_bytes
        self.vram_attribution = vram_attribution
        self.reservation_ledger = reservation_ledger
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
        self._init_vram_baseline()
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
    def _init_vram_baseline(self) -> None:
        """Capture whole-device VRAM before the task starts allocating.

        Runner normally passes a baseline captured just before Popen; this
        fallback keeps direct TaskMonitor use working.
        """
        if self.baseline_vram_bytes is not None:
            return
        if self.gpu is None or self.device is None or self.device.kind != "cuda":
            return
        try:
            self.baseline_vram_bytes = self.gpu.device_used_vram(self.device.device_id)
        except Exception:
            self.baseline_vram_bytes = None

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
        pss = 0
        pss_available = True
        cpu_seconds = 0.0
        num_processes = 0
        for pid in pids:
            try:
                proc = psutil.Process(pid)
                info = proc.memory_info()
                rss += int(info.rss)
                try:
                    full = proc.memory_full_info()
                    pss_value = getattr(full, "pss", None)
                    if pss_value is None:
                        pss_available = False
                    else:
                        pss += int(pss_value)
                except (psutil.AccessDenied, AttributeError, NotImplementedError, OSError):
                    pss_available = False
                times = proc.cpu_times()
                cpu_seconds += float(times.user) + float(times.system)
                num_processes += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        if num_processes == 0:
            host_mem: int | None = None
            host_mem_source = "unknown"
            host_known = False
            pss_value_out: int | None = None
        elif pss_available:
            host_mem = pss
            host_mem_source = "pss"
            host_known = True
            pss_value_out = pss
        else:
            host_mem = rss
            host_mem_source = "rss"
            host_known = True
            pss_value_out = None

        cpu_percent = 0.0
        if self._last_cpu_ts is not None and self._last_cpu_seconds is not None:
            dt = ts - self._last_cpu_ts
            if dt > 0:
                cpu_percent = max(0.0, (cpu_seconds - self._last_cpu_seconds) / dt * 100.0)
        self._last_cpu_ts = ts
        self._last_cpu_seconds = cpu_seconds

        vram: int | None = None
        vram_source = "unknown"
        pid_vram: int | None = None
        pid_matched = False
        device_delta: int | None = None
        gpu_process_count: int | None = None
        if self.gpu is not None and self.device is not None and self.device.kind == "cuda":
            try:
                # Keep the process-tree PID sum running at all times. It is
                # only selected when the startup probe verified that NVML and
                # our PID namespace agree.
                proc_mem = self.gpu.process_memory(self.device.device_id)
                gpu_process_count = len(proc_mem)
                matched_pids = [pid for pid in pids if pid in proc_mem]
                pid_matched = bool(matched_pids)
                if pid_matched:
                    pid_vram = sum(int(proc_mem[pid]) for pid in matched_pids)

                # Device delta remains the fallback. It is only trusted when
                # the card has exactly one GPU process.
                if gpu_process_count == 1:
                    current = self.gpu.device_used_vram(self.device.device_id)
                    if current is not None and self.baseline_vram_bytes is not None:
                        device_delta = max(
                            0, int(current) - int(self.baseline_vram_bytes)
                        )

                if (
                    self.vram_attribution is not None
                    and self.vram_attribution.is_pid_mode()
                    and pid_vram is not None
                    and pid_vram > 0
                ):
                    vram = pid_vram
                    vram_source = "pid"
                elif device_delta is not None:
                    vram = device_delta
                    vram_source = "nvml_delta"
            except Exception:
                logger.debug("GPU VRAM sample failed for %s", self.device.device_id, exc_info=True)

        if self.reservation_ledger is not None:
            self.reservation_ledger.raise_observed(
                self.task_id,
                host_bytes=host_mem if host_known else None,
                vram_bytes=vram,
            )

        return {
            "ts": ts,
            "host_rss_bytes": int(rss),
            "host_pss_bytes": pss_value_out,
            "host_mem_bytes": int(host_mem) if host_mem is not None else None,
            "host_mem_source": host_mem_source,
            "host_known": host_known,
            "host_cpu_percent": float(cpu_percent),
            "vram_bytes": int(vram) if vram is not None else None,
            "vram_source": vram_source,
            "pid_vram_bytes": int(pid_vram) if pid_vram is not None else None,
            "pid_matched": pid_matched,
            "device_delta_vram_bytes": (
                int(device_delta) if device_delta is not None else None
            ),
            "vram_baseline_bytes": self.baseline_vram_bytes,
            "gpu_process_count": gpu_process_count,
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
            "vram_baseline_bytes": self.baseline_vram_bytes,
            "host_rss_bytes": stats("host_rss_bytes"),
            "host_mem_bytes": self._host_mem_stats(),
            "host_cpu_percent": stats("host_cpu_percent"),
            "vram_bytes": self._vram_stats(),
            "pid_vram_bytes": self._pid_vram_stats(),
            "num_processes": stats("num_processes"),
        }

    def _host_mem_stats(self) -> dict[str, Any]:
        values: list[int] = []
        sources: set[str] = set()
        for sample in self._samples:
            value = sample.get("host_mem_bytes")
            if value is None:
                value = sample.get("host_rss_bytes")
                source = "rss"
            else:
                source = str(sample.get("host_mem_source") or "unknown")
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            if not sample.get("host_known", True):
                continue
            values.append(int(value))
            sources.add(source)
        source = next(iter(sources)) if len(sources) == 1 else (
            "mixed" if sources else "unknown"
        )
        if not values:
            return {
                "peak": None,
                "mean": None,
                "p95": None,
                "p99": None,
                "last": None,
                "known_samples": 0,
                "unknown_samples": len(self._samples),
                "source": source,
            }
        return {
            "peak": int(max(values)),
            "mean": sum(values) / len(values),
            "p95": float(percentile([float(v) for v in values], 0.95)),
            "p99": float(percentile([float(v) for v in values], 0.99)),
            "last": int(values[-1]),
            "known_samples": len(values),
            "unknown_samples": len(self._samples) - len(values),
            "source": source,
        }

    def _vram_stats(self) -> dict[str, Any]:
        values = [
            int(sample["vram_bytes"])
            for sample in self._samples
            if isinstance(sample.get("vram_bytes"), (int, float))
            and not isinstance(sample.get("vram_bytes"), bool)
        ]
        sources = sorted(
            {
                str(sample.get("vram_source"))
                for sample in self._samples
                if sample.get("vram_source")
            }
        )
        source = sources[0] if len(sources) == 1 else ("mixed" if sources else "unknown")
        if not values:
            return {
                "peak": None,
                "mean": None,
                "p95": None,
                "p99": None,
                "last": None,
                "known_samples": 0,
                "unknown_samples": len(self._samples),
                "source": source,
            }
        return {
            "peak": int(max(values)),
            "mean": sum(values) / len(values),
            "p95": float(percentile([float(v) for v in values], 0.95)),
            "p99": float(percentile([float(v) for v in values], 0.99)),
            "last": int(values[-1]),
            "known_samples": len(values),
            "unknown_samples": len(self._samples) - len(values),
            "source": source,
        }

    def _pid_vram_stats(self) -> dict[str, Any]:
        values = [
            int(sample["pid_vram_bytes"])
            for sample in self._samples
            if isinstance(sample.get("pid_vram_bytes"), (int, float))
            and not isinstance(sample.get("pid_vram_bytes"), bool)
        ]
        if not values:
            return {
                "peak": None,
                "mean": None,
                "p95": None,
                "p99": None,
                "last": None,
                "known_samples": 0,
            }
        return {
            "peak": int(max(values)),
            "mean": sum(values) / len(values),
            "p95": float(percentile([float(v) for v in values], 0.95)),
            "p99": float(percentile([float(v) for v in values], 0.99)),
            "last": int(values[-1]),
            "known_samples": len(values),
        }
