from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from ..config import MonitorConfig, RunnerConfig
from ..monitor.gpu import GpuBackend
from ..monitor.pid_probe import VramAttributionState
from ..monitor.task_monitor import TaskMonitor
from ..processes import new_session_kwargs, process_info
from ..scheduler.reservation import ResourceLedger
from ..types import DeviceInfo, TaskResult, TaskSpec, TaskStatus
from ..utils import atomic_write_json, ensure_dir, kill_process_tree, read_json

logger = logging.getLogger(__name__)

_OOM_PATTERNS = (
    "cuda out of memory",
    "cudaerroroutofmemory",
    "out of memory",
    "outofmemoryerror",
    "npu out of memory",
    "alloc failed",
)


class Runner:
    """Supervise one task subprocess.

    The Runner owns process creation, the single device-visibility env var,
    process-tree cleanup, timeout, result parsing and the per-task monitor.
    It never decides where/when a task runs.
    """

    def __init__(
        self,
        *,
        spec: TaskSpec,
        device: DeviceInfo,
        runner_config: RunnerConfig,
        monitor_config: MonitorConfig,
        result_queue: "queue.Queue[TaskResult]",
        gpu: GpuBackend | None = None,
        config_hash: str = "",
        base_dir: Path | None = None,
        vram_attribution: VramAttributionState | None = None,
        reservation_ledger: ResourceLedger | None = None,
    ) -> None:
        self.spec = spec
        self.device = device
        self.runner_config = runner_config
        self.monitor_config = monitor_config
        self.result_queue = result_queue
        self.gpu = gpu
        self.config_hash = config_hash
        self.base_dir = base_dir
        self.vram_attribution = vram_attribution
        self.reservation_ledger = reservation_ledger
        self.thread: threading.Thread | None = None
        self.proc: subprocess.Popen[str] | None = None
        self.monitor: TaskMonitor | None = None
        self._lock = threading.RLock()
        self._terminate_reason: str | None = None
        self.started_at: float | None = None
        self.ended_at: float | None = None
        # Process identity captured right after spawn. Used by the stop CLI to
        # avoid killing an unrelated process after PID reuse.
        self._pgid: int | None = None
        self._pid_starttime: int | None = None
        self._pid_create_time: float | None = None

    # ------------------------------------------------------------------
    @property
    def pid(self) -> int | None:
        with self._lock:
            return self.proc.pid if self.proc is not None else None

    @property
    def pgid(self) -> int | None:
        with self._lock:
            return self._pgid

    @property
    def pid_starttime(self) -> int | None:
        with self._lock:
            return self._pid_starttime

    @property
    def pid_create_time(self) -> float | None:
        with self._lock:
            return self._pid_create_time

    def is_alive(self) -> bool:
        with self._lock:
            return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        self.thread = threading.Thread(
            target=self._run_guarded, name=f"runner-{self.spec.task_id}", daemon=True
        )
        self.thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self.thread is not None:
            self.thread.join(timeout=timeout)

    def terminate(self, reason: str) -> None:
        with self._lock:
            if self._terminate_reason is None:
                self._terminate_reason = reason
            pid = self.proc.pid if self.proc is not None else None
        if pid is not None:
            logger.warning("Terminating task %s (pid=%s): %s", self.spec.task_id, pid, reason)
            kill_process_tree(pid, grace_s=self.runner_config.term_grace_s)

    # ------------------------------------------------------------------
    def _run_guarded(self) -> None:
        try:
            result = self._run()
        except Exception as exc:  # never let a runner thread die silently
            logger.exception("Runner crashed for task %s", self.spec.task_id)
            result = TaskResult(
                task_id=self.spec.task_id,
                status=TaskStatus.FAILED,
                error_type="runner_exception",
                error_message=str(exc),
                trial_id=self.spec.trial_id,
                family=self.spec.family,
                device_id=self.device.device_id,
                workdir=self.spec.workdir,
                result_path=self.spec.result_path,
            )
        self.result_queue.put(result)

    def _run(self) -> TaskResult:
        self.started_at = time.time()
        workdir = ensure_dir(self.spec.workdir)
        base_dir = Path(self.base_dir) if self.base_dir is not None else workdir
        run_cwd = Path(self.spec.cwd) if self.spec.cwd is not None else base_dir
        if not run_cwd.is_absolute():
            run_cwd = base_dir / run_cwd
        log_dir = ensure_dir(workdir / "logs")
        stdout_path = log_dir / "stdout.log"
        stderr_path = log_dir / "stderr.log"
        result_path = Path(self.spec.result_path or workdir / self.runner_config.result_filename)
        if not result_path.is_absolute():
            result_path = workdir / result_path
        self.spec.result_path = result_path
        result_path.parent.mkdir(parents=True, exist_ok=True)
        monitor_dir = ensure_dir(workdir / "resource_monitor")

        env = os.environ.copy()
        env.update({str(k): str(v) for k, v in self.spec.env.items()})
        # Device visibility is set exactly once, at the outermost task process.
        if self.device.kind == "cuda":
            env["CUDA_VISIBLE_DEVICES"] = self.device.device_id
        elif self.device.kind == "npu":
            env["ASCEND_RT_VISIBLE_DEVICES"] = str(self.device.index)
        else:
            # CPU device: do not leak an inherited GPU visibility setting.
            env.pop("CUDA_VISIBLE_DEVICES", None)
            env.pop("ASCEND_RT_VISIBLE_DEVICES", None)
        env["ORCH_TASK_ID"] = self.spec.task_id
        env["ORCH_TRIAL_ID"] = str(self.spec.trial_id) if self.spec.trial_id is not None else ""
        env["ORCH_WORKDIR"] = str(workdir)
        env["ORCH_EXPERIMENT_DIR"] = str(self.spec.experiment_dir or workdir)
        env["ORCH_CWD"] = str(run_cwd)
        env["ORCH_RESULT_PATH"] = str(result_path)
        env["ORCH_DEVICE_ID"] = self.device.device_id
        env["ORCH_SELF_REPORT_PATH"] = str(monitor_dir / "self_report.json")

        stdout_fh = open(stdout_path, "w", encoding="utf-8")
        stderr_fh = open(stderr_path, "w", encoding="utf-8")
        baseline_vram: int | None = None
        if self.gpu is not None and self.device.kind == "cuda":
            try:
                baseline_vram = self.gpu.device_used_vram(self.device.device_id)
            except Exception:
                logger.debug("Could not capture VRAM baseline for %s", self.device.device_id)
        try:
            popen_kwargs: dict[str, Any] = new_session_kwargs()
            try:
                with self._lock:
                    self.proc = subprocess.Popen(
                        self.spec.command,
                        cwd=str(run_cwd),
                        env=env,
                        stdout=stdout_fh,
                        stderr=stderr_fh,
                        text=True,
                        **popen_kwargs,
                    )
                    info = process_info(self.proc.pid)
                    if info is not None:
                        self._pgid = info.pgid
                        self._pid_starttime = info.starttime
                        self._pid_create_time = info.create_time
            except OSError as exc:
                return self._result(
                    TaskStatus.FAILED,
                    error_type="spawn_error",
                    error_message=str(exc),
                    exit_code=None,
                    summary=None,
                )

            # A watchdog could have requested termination before Popen returned.
            with self._lock:
                early_reason = self._terminate_reason
            if early_reason is not None:
                kill_process_tree(self.proc.pid, grace_s=self.runner_config.term_grace_s)

            self.monitor = TaskMonitor(
                root_pid=self.proc.pid,
                workdir=workdir,
                task_id=self.spec.task_id,
                trial_id=self.spec.trial_id,
                family=self.spec.family,
                config_hash=self.config_hash,
                device=self.device,
                gpu=self.gpu,
                interval_s=self.monitor_config.interval_s,
                flush_every_samples=self.monitor_config.flush_every_samples,
                baseline_vram_bytes=baseline_vram,
                vram_attribution=self.vram_attribution,
                reservation_ledger=self.reservation_ledger,
            )
            self.monitor.start()

            timeout_s = self.spec.timeout_s or self.runner_config.default_timeout_s
            timed_out = False
            try:
                self.proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                self.terminate("timeout")
                try:
                    self.proc.wait(timeout=self.runner_config.term_grace_s + 2)
                except subprocess.TimeoutExpired:
                    try:
                        self.proc.kill()
                    except OSError:
                        pass

            with self._lock:
                terminate_reason = self._terminate_reason
            exit_code = self.proc.returncode
            summary = self._stop_monitor()
            stderr_tail = self._tail(stderr_path)

            if terminate_reason in {"host_oom_guard", "cancelled"}:
                status = (
                    TaskStatus.HOST_OOM_GUARD
                    if terminate_reason == "host_oom_guard"
                    else TaskStatus.CANCELLED
                )
                return self._result(
                    status,
                    error_type=terminate_reason,
                    error_message=f"terminated by orchestrator: {terminate_reason}",
                    exit_code=exit_code,
                    summary=summary,
                )
            if timed_out or terminate_reason == "timeout":
                return self._result(
                    TaskStatus.TIMEOUT,
                    error_type="timeout",
                    error_message=f"timeout after {timeout_s}s",
                    exit_code=exit_code,
                    summary=summary,
                )

            payload = read_json(result_path, None)
            if exit_code != 0:
                error_type = self._detect_oom(stderr_tail) or "nonzero_exit"
                message = self._error_message(payload) or f"exit code {exit_code}"
                return self._result(
                    TaskStatus.FAILED,
                    error_type=error_type,
                    error_message=message,
                    exit_code=exit_code,
                    summary=summary,
                )
            if payload is None:
                error_type = self._detect_oom(stderr_tail) or "missing_result"
                return self._result(
                    TaskStatus.FAILED,
                    error_type=error_type,
                    error_message=f"result file not found: {result_path}",
                    exit_code=exit_code,
                    summary=summary,
                )

            status_text = str(payload.get("status", "ok")).lower()
            if status_text not in {"ok", "success", "succeeded"}:
                error_type = str(payload.get("error_type") or "task_reported_failure")
                message = str(payload.get("error_message") or status_text)
                return self._result(
                    TaskStatus.FAILED,
                    error_type=error_type,
                    error_message=message,
                    exit_code=exit_code,
                    summary=summary,
                )

            objectives = self._parse_objectives(payload.get("objectives"))
            if objectives is None:
                return self._result(
                    TaskStatus.FAILED,
                    error_type="missing_objectives",
                    error_message="result.json has no numeric objectives",
                    exit_code=exit_code,
                    summary=summary,
                )
            return self._result(
                TaskStatus.SUCCEEDED,
                objectives=objectives,
                exit_code=exit_code,
                summary=summary,
            )
        finally:
            stdout_fh.close()
            stderr_fh.close()

    # ------------------------------------------------------------------
    def _stop_monitor(self) -> dict[str, Any] | None:
        monitor = self.monitor
        if monitor is None:
            return None
        monitor.stop()
        monitor.join(timeout=max(5.0, self.monitor_config.interval_s * 3))
        summary = getattr(monitor, "summary", None)
        if not summary:
            summary = read_json(monitor.summary_path, None)
        return self._merge_self_report(summary)

    def _merge_self_report(
        self, summary: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Merge the task's optional self-reported VRAM peak.

        Priority is verified per-PID VRAM, then self-report, then device
        delta/unknown. Contract: ``<workdir>/resource_monitor/self_report.json``
        with ``{"peak_vram": <bytes>}`` (``peak_vram_bytes`` is accepted as an
        alias). Invalid or missing files leave the monitor summary unchanged.
        """
        workdir = Path(self.spec.workdir)
        report_path = workdir / "resource_monitor" / "self_report.json"
        payload = read_json(report_path, None)
        if payload is None:
            return summary
        if not isinstance(payload, dict):
            logger.warning("Ignoring %s: self_report must be a JSON object", report_path)
            return summary
        raw = payload.get("peak_vram")
        if raw is None:
            raw = payload.get("peak_vram_bytes")
        if isinstance(raw, bool):
            raw = None
        try:
            peak = int(raw)
            if peak < 0:
                raise ValueError("negative peak")
        except (TypeError, ValueError, OverflowError):
            logger.warning("Ignoring %s: peak_vram must be a non-negative integer", report_path)
            return summary

        if summary is None:
            summary = {
                "task_id": self.spec.task_id,
                "trial_id": self.spec.trial_id,
                "family": self.spec.family,
                "device_id": self.device.device_id,
                "sample_count": 0,
                "host_mem_bytes": {
                    "peak": None,
                    "mean": None,
                    "p95": None,
                    "p99": None,
                    "last": None,
                    "known_samples": 0,
                    "unknown_samples": 0,
                    "source": "unknown",
                },
            }
        vram_stats = summary.get("vram_bytes")
        if not isinstance(vram_stats, dict):
            vram_stats = {}
        else:
            vram_stats = dict(vram_stats)
        # A verified per-PID measurement is the primary source. Keep it even
        # when self-report exists; self-report becomes the fallback when PID
        # attribution is unavailable or zero.
        pid_selected = (
            vram_stats.get("source") == "pid"
            and isinstance(vram_stats.get("peak"), (int, float))
            and int(vram_stats["peak"]) > 0
        )
        summary["self_report"] = {
            "peak_vram": peak,
            "path": str(report_path),
        }
        if pid_selected:
            vram_stats["self_report_peak"] = peak
        else:
            vram_stats["observed_peak"] = vram_stats.get("peak")
            vram_stats["peak"] = peak
            vram_stats["source"] = "self_report"
        summary["vram_bytes"] = vram_stats
        summary_path = workdir / "resource_monitor" / "summary.json"
        try:
            ensure_dir(summary_path.parent)
            atomic_write_json(summary_path, summary)
        except OSError:
            logger.warning("Could not write merged summary to %s", summary_path, exc_info=True)
        return summary

    def _result(
        self,
        status: TaskStatus,
        *,
        objectives: tuple[float, ...] | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
        exit_code: int | None = None,
        summary: dict[str, Any] | None = None,
    ) -> TaskResult:
        self.ended_at = time.time()
        result = TaskResult(
            task_id=self.spec.task_id,
            status=status,
            objectives=objectives,
            error_type=error_type,
            error_message=error_message,
            exit_code=exit_code,
            started_at=self.started_at,
            ended_at=self.ended_at,
            duration_s=(self.ended_at - self.started_at) if self.started_at else None,
            device_id=self.device.device_id,
            workdir=self.spec.workdir,
            result_path=self.spec.result_path,
            resource_summary=summary,
            trial_id=self.spec.trial_id,
            family=self.spec.family,
        )
        self._write_meta(result)
        return result

    def _write_meta(self, result: TaskResult) -> None:
        path = Path(self.spec.workdir) / "resource_monitor" / "meta.json"
        meta = read_json(path, {}) or {}
        meta.update(
            {
                "task_id": self.spec.task_id,
                "trial_id": self.spec.trial_id,
                "family": self.spec.family,
                "config_hash": self.config_hash,
                "device_id": self.device.device_id,
                "device_name": self.device.name,
                "started_at": result.started_at,
                "ended_at": result.ended_at,
                "status": result.status.value,
                "error_type": result.error_type,
                "exit_code": result.exit_code,
            }
        )
        atomic_write_json(path, meta)

    @staticmethod
    def _parse_objectives(value: Any) -> tuple[float, ...] | None:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return (float(value),)
        if isinstance(value, (list, tuple)):
            try:
                return tuple(float(v) for v in value)
            except (TypeError, ValueError):
                return None
        return None

    @staticmethod
    def _error_message(payload: Any) -> str | None:
        if isinstance(payload, dict):
            msg = payload.get("error_message")
            return str(msg) if msg is not None else None
        return None

    @staticmethod
    def _detect_oom(text: str) -> str | None:
        lowered = (text or "").lower()
        if any(pattern in lowered for pattern in _OOM_PATTERNS):
            return "vram_oom"
        return None

    @staticmethod
    def _tail(path: Path, max_bytes: int = 16_384) -> str:
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - max_bytes))
                return fh.read().decode("utf-8", errors="replace")
        except OSError:
            return ""
