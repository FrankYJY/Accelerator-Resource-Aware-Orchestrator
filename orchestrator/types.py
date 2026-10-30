from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Literal


class TaskStatus(str, Enum):
    """Lifecycle states understood by the dispatcher and TaskSource."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    SKIPPED_NEVER_FITS = "skipped_never_fits"
    HOST_OOM_GUARD = "host_oom_guard"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in {
            TaskStatus.SUCCEEDED,
            TaskStatus.FAILED,
            TaskStatus.TIMEOUT,
            TaskStatus.SKIPPED_NEVER_FITS,
            TaskStatus.HOST_OOM_GUARD,
            TaskStatus.CANCELLED,
        }


@dataclass
class TaskSpec:
    """A single unit of work: one subprocess, one output directory, one device."""

    task_id: str
    command: list[str]
    workdir: Path
    # Task experiment folder: the bash pipeline writes its data here.
    experiment_dir: Path | None = None
    # Execution directory (Popen cwd). If None, the orchestrator base_dir is
    # used; relative values are resolved against base_dir by Runner.
    cwd: Path | None = None
    family: str = "default"
    trial_id: str | None = None
    config: dict[str, Any] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    result_path: Path | None = None
    timeout_s: float | None = None
    created_at: float = field(default_factory=time.time)
    device_id: str | None = None  # assigned by the scheduler

    def __post_init__(self) -> None:
        self.workdir = Path(self.workdir)
        if self.experiment_dir is not None:
            self.experiment_dir = Path(self.experiment_dir)
        if self.cwd is not None:
            self.cwd = Path(self.cwd)
        if self.result_path is None:
            self.result_path = self.workdir / "result.json"
        else:
            self.result_path = Path(self.result_path)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "trial_id": self.trial_id,
            "family": self.family,
            "command": list(self.command),
            "workdir": str(self.workdir),
            "experiment_dir": str(self.experiment_dir) if self.experiment_dir is not None else None,
            "cwd": str(self.cwd) if self.cwd is not None else None,
            "result_path": str(self.result_path),
            "timeout_s": self.timeout_s,
            "device_id": self.device_id,
            "created_at": self.created_at,
        }


@dataclass
class ResourceDemand:
    """Predicted peak demand of one task.

    vram_bytes is per device; host_mem_bytes is the whole process tree.
    cpu_cores is advisory only and currently not used for admission.
    """

    vram_bytes: int = 0
    host_mem_bytes: int = 0
    cpu_cores: float = 0.0
    confidence: float = 0.0
    source: str = "default"

    def to_dict(self) -> dict[str, Any]:
        return {
            "vram_bytes": int(self.vram_bytes),
            "host_mem_bytes": int(self.host_mem_bytes),
            "cpu_cores": float(self.cpu_cores),
            "confidence": float(self.confidence),
            "source": self.source,
        }


@dataclass
class ResourceEstimate:
    demand: ResourceDemand
    feasibility: Literal["fits_now", "fits_when_idle", "never_fits", "unknown"] = "unknown"
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "demand": self.demand.to_dict(),
            "feasibility": self.feasibility,
            "reason": self.reason,
        }


@dataclass
class AdmissionDecision:
    task_id: str
    state: Literal["admit_now", "queued", "skipped_never_fits", "cancelled"]
    reason: str = ""
    device_id: str | None = None
    estimate: ResourceEstimate | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ts": time.time(),
            "task_id": self.task_id,
            "state": self.state,
            "reason": self.reason,
            "device_id": self.device_id,
        }
        if self.estimate is not None:
            out["estimate"] = self.estimate.to_dict()
        return out


@dataclass
class TaskResult:
    task_id: str
    status: TaskStatus
    objectives: tuple[float, ...] | None = None
    error_type: str | None = None
    error_message: str | None = None
    exit_code: int | None = None
    started_at: float | None = None
    ended_at: float | None = None
    duration_s: float | None = None
    device_id: str | None = None
    workdir: Path | None = None
    result_path: Path | None = None
    resource_summary: dict[str, Any] | None = None
    trial_id: str | None = None
    family: str = "default"

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "trial_id": self.trial_id,
            "family": self.family,
            "status": self.status.value,
            "objectives": list(self.objectives) if self.objectives is not None else None,
            "error_type": self.error_type,
            "error_message": self.error_message,
            "exit_code": self.exit_code,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_s": self.duration_s,
            "device_id": self.device_id,
            "workdir": str(self.workdir) if self.workdir else None,
            "result_path": str(self.result_path) if self.result_path else None,
            "resource_summary": self.resource_summary,
        }


@dataclass
class DeviceInfo:
    device_id: str  # stable id, e.g. GPU UUID; "cpu" for CPU-only
    index: int
    name: str
    total_vram_bytes: int = 0
    used_vram_bytes: int = 0
    kind: str = "cuda"  # cuda | npu | cpu
    env_var: str = "CUDA_VISIBLE_DEVICES"
    utilization: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "index": self.index,
            "name": self.name,
            "total_vram_bytes": int(self.total_vram_bytes),
            "used_vram_bytes": int(self.used_vram_bytes),
            "kind": self.kind,
            "env_var": self.env_var,
            "utilization": self.utilization,
        }


@dataclass
class RunCounts:
    asked: int = 0
    queued: int = 0
    running: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "asked": self.asked,
            "queued": self.queued,
            "running": self.running,
            "completed": self.completed,
            "failed": self.failed,
            "skipped": self.skipped,
            "cancelled": self.cancelled,
        }
