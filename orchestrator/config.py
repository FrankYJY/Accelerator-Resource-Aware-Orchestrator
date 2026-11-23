from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .utils import GIB

try:  # PyYAML is optional; JSON always works.
    import yaml  # type: ignore
except Exception:  # pragma: no cover - environment dependent
    yaml = None


@dataclass
class StudyConfig:
    storage: str = "sqlite:///optuna.db"
    name: str = "default"
    direction: str = "maximize"
    sampler_startup_trials: int | None = None


@dataclass
class SourceConfig:
    kind: str = "optuna"  # optuna | grid
    module: str = "examples.fake_search"
    suggest: str = "suggest"
    grid: str = "grid"
    build_task: str = "build_task"
    family: str = "default"
    config_format: str = "json"  # json | yaml (written before build_task)
    replicates: int = 1  # grid mode: number of full grid passes
    # Extra directories prepended to the core process sys.path before importing
    # `module`. Absolute paths, or relative to the config file.
    sys_path: list[str] = field(default_factory=list)


@dataclass
class ColdStartConfig:
    enabled: bool = True
    per_device: int = 3


@dataclass
class HostMemConfig:
    reserve_gib: float = 5.0
    reserve_ratio: float = 0.05
    hard_ratio: float = 0.5
    samples_below_hard: int = 3


@dataclass
class PidProbeConfig:
    # Startup probe: launch a short CUDA process and check whether its PID is
    # visible in NVML. If enough probes match, per-PID VRAM attribution is
    # enabled for the run.
    enabled: bool = True
    attempts: int = 3
    required_matches: int = 2
    hold_s: float = 5.0
    timeout_s: float = 20.0
    memory_mib: int = 256
    # Python executable that can import torch and initialize CUDA. None uses
    # the orchestrator interpreter.
    python: str | None = None


@dataclass
class MonitorConfig:
    interval_s: float = 1.0
    flush_every_samples: int = 5
    enable_gpu: bool = True
    pid_probe: PidProbeConfig = field(default_factory=PidProbeConfig)


@dataclass
class RunnerConfig:
    result_filename: str = "result.json"
    default_timeout_s: float | None = None
    term_grace_s: float = 5.0


@dataclass
class PredictorConfig:
    default_host_mib: float = 1024.0
    default_vram_mib: float = 1024.0
    safety_factor: float = 1.15


@dataclass
class DashboardConfig:
    enabled: bool = True
    resource_host: str = "0.0.0.0"
    resource_port: int = 8010
    hpo_host: str = "0.0.0.0"
    hpo_port: int = 8011
    interval_s: float = 2.0


PLACEMENT_POLICIES = frozenset(
    {"least_loaded", "best_fit", "first_fit", "round_robin", "by_utilization"}
)


@dataclass
class SchedulerConfig:
    # Which fitting device to choose; admission margin checks are unchanged.
    placement_policy: str = "least_loaded"
    # Fixed per-device headroom excluded from reservation capacity.
    vram_reserve_mib: int = 0
    # Concurrency caps; None means unlimited.
    max_running: int | None = None
    max_running_per_device: int | None = None
    # These caps apply to cold-start, ramp and normal scheduling.


@dataclass
class OrchestratorConfig:
    experiment_root: Path
    # Base for relative config paths. None means "use the config file dir"
    # when loaded from disk; manually constructed configs may leave it None.
    base_dir: Path | None = None
    study: StudyConfig = field(default_factory=StudyConfig)
    source: SourceConfig = field(default_factory=SourceConfig)
    scheduler: SchedulerConfig = field(default_factory=SchedulerConfig)
    cold_start: ColdStartConfig = field(default_factory=ColdStartConfig)
    host_mem: HostMemConfig = field(default_factory=HostMemConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    runner: RunnerConfig = field(default_factory=RunnerConfig)
    predictor: PredictorConfig = field(default_factory=PredictorConfig)
    dashboard: DashboardConfig = field(default_factory=DashboardConfig)
    # Exactly one of target_trials / increment_trials may be non-null.
    # target_trials is cumulative over the study; increment_trials is this run.
    # Both null = unbounded; stop manually with one Ctrl+C or the stop file.
    target_trials: int | None = None
    increment_trials: int | None = None
    count_mode: str = "completed_running"  # completed_running | asked
    max_asked: int | None = None
    # Queue depth limit (asked but not moved into the running set).
    max_pending: int = 8
    # Max asked-but-not-finished tasks (queued + running). None falls back to
    # max_pending so existing configs get a real outstanding cap.
    max_outstanding: int | None = None
    # Global minimum interval between two task starts, in seconds.
    # 0 disables the gate. Applies to cold-start and normal starts.
    min_start_interval_s: float = 0.0
    state_write_interval_s: float = 2.0
    devices: list[dict[str, Any]] | None = None
    # Convenience for CUDA: select physical GPU indices and resolve UUIDs /
    # memory at startup through NVML. Mutually exclusive with `devices`.
    device_indices: list[int] | None = None

    # ------------------------------------------------------------------
    @property
    def task_root(self) -> Path:
        return self.experiment_root / "tasks"

    @property
    def monitor_root(self) -> Path:
        return self.experiment_root / "resource_monitor"

    @property
    def orchestrator_root(self) -> Path:
        return self.experiment_root / "orchestrator"

    @property
    def logs_root(self) -> Path:
        return self.experiment_root / "logs"

    def prepare_dirs(self) -> None:
        for path in (
            self.experiment_root,
            self.task_root,
            self.monitor_root,
            self.orchestrator_root,
            self.logs_root,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def validate(self) -> None:
        if not self.study.storage:
            raise ValueError("study.storage must not be empty")
        if self.study.direction not in {"maximize", "minimize"}:
            raise ValueError("study.direction must be 'maximize' or 'minimize' (multi-objective is not supported yet)")
        if self.study.sampler_startup_trials is not None and self.study.sampler_startup_trials < 0:
            raise ValueError("study.sampler_startup_trials must be >= 0 or null")

        if self.source.kind not in {"optuna", "grid"}:
            raise ValueError("source.kind must be 'optuna' or 'grid' (the fake source is used only in tests)")
        for name in ("module", "build_task", "family"):
            if not getattr(self.source, name):
                raise ValueError(f"source.{name} must not be empty")
        if self.source.kind == "optuna" and not self.source.suggest:
            raise ValueError("source.suggest must not be empty for source.kind=optuna")
        if self.source.kind == "grid":
            if not self.source.grid:
                raise ValueError("source.grid must not be empty for source.kind=grid")
            if self.source.replicates < 1:
                raise ValueError("source.replicates must be >= 1")
        if self.source.config_format not in {"json", "yaml"}:
            raise ValueError("source.config_format must be 'json' or 'yaml'")
        if not isinstance(self.source.sys_path, list):
            raise ValueError("source.sys_path must be a list of directories")

        if self.scheduler.placement_policy not in PLACEMENT_POLICIES:
            allowed = ", ".join(sorted(PLACEMENT_POLICIES))
            raise ValueError(
                f"scheduler.placement_policy must be one of: {allowed}"
            )
        if self.scheduler.vram_reserve_mib < 0:
            raise ValueError("scheduler.vram_reserve_mib must be >= 0")
        if (
            self.scheduler.max_running is not None
            and self.scheduler.max_running < 1
        ):
            raise ValueError("scheduler.max_running must be >= 1 or null")
        if (
            self.scheduler.max_running_per_device is not None
            and self.scheduler.max_running_per_device < 1
        ):
            raise ValueError("scheduler.max_running_per_device must be >= 1 or null")

        if self.cold_start.per_device < 0:
            raise ValueError("cold_start.per_device must be >= 0")
        if self.host_mem.reserve_gib < 0:
            raise ValueError("host_mem.reserve_gib must be >= 0")
        if not (0 <= self.host_mem.reserve_ratio <= 1):
            raise ValueError("host_mem.reserve_ratio must be in [0, 1]")
        if not (0 < self.host_mem.hard_ratio <= 1):
            raise ValueError("host_mem.hard_ratio must be in (0, 1]")
        if self.host_mem.samples_below_hard < 1:
            raise ValueError("host_mem.samples_below_hard must be >= 1")

        if self.monitor.interval_s <= 0:
            raise ValueError("monitor.interval_s must be > 0")
        if self.monitor.flush_every_samples < 1:
            raise ValueError("monitor.flush_every_samples must be >= 1")
        probe = self.monitor.pid_probe
        if probe.attempts < 1:
            raise ValueError("monitor.pid_probe.attempts must be >= 1")
        if not (1 <= probe.required_matches <= probe.attempts):
            raise ValueError(
                "monitor.pid_probe.required_matches must be between 1 and attempts"
            )
        if probe.hold_s <= 0:
            raise ValueError("monitor.pid_probe.hold_s must be > 0")
        if probe.timeout_s <= 0:
            raise ValueError("monitor.pid_probe.timeout_s must be > 0")
        if probe.memory_mib < 0:
            raise ValueError("monitor.pid_probe.memory_mib must be >= 0")

        if not self.runner.result_filename:
            raise ValueError("runner.result_filename must not be empty")
        if self.runner.default_timeout_s is not None and self.runner.default_timeout_s <= 0:
            raise ValueError("runner.default_timeout_s must be > 0 or null")
        if self.runner.term_grace_s <= 0:
            raise ValueError("runner.term_grace_s must be > 0")

        if self.predictor.default_host_mib < 0 or self.predictor.default_vram_mib < 0:
            raise ValueError("predictor default MiB values must be >= 0")
        if self.predictor.safety_factor < 1.0:
            raise ValueError("predictor.safety_factor must be >= 1.0")

        if self.count_mode not in {"completed_running", "asked"}:
            raise ValueError("count_mode must be 'completed_running' or 'asked'")
        if self.target_trials is not None and self.increment_trials is not None:
            raise ValueError("only one of target_trials / increment_trials may be non-null")
        if self.target_trials is not None and self.target_trials < 1:
            raise ValueError("target_trials must be >= 1 or null")
        if self.increment_trials is not None and self.increment_trials < 1:
            raise ValueError("increment_trials must be >= 1 or null")
        if self.max_asked is not None and self.max_asked < 1:
            raise ValueError("max_asked must be >= 1 or null")
        if self.max_pending < 1:
            raise ValueError("max_pending must be >= 1")
        if self.max_outstanding is not None and self.max_outstanding < 1:
            raise ValueError("max_outstanding must be >= 1 or null")
        if self.min_start_interval_s < 0:
            raise ValueError("min_start_interval_s must be >= 0")
        if self.state_write_interval_s <= 0:
            raise ValueError("state_write_interval_s must be > 0")

        for name in ("resource_host", "hpo_host"):
            if not getattr(self.dashboard, name):
                raise ValueError(f"dashboard.{name} must not be empty")
        for name in ("resource_port", "hpo_port"):
            port = getattr(self.dashboard, name)
            if not (1 <= int(port) <= 65535):
                raise ValueError(f"dashboard.{name} must be in 1..65535")
        if self.dashboard.interval_s <= 0:
            raise ValueError("dashboard.interval_s must be > 0")

        if self.devices is not None:
            if not isinstance(self.devices, list):
                raise ValueError("devices must be a list or null")
            for idx, item in enumerate(self.devices):
                if not isinstance(item, dict):
                    raise ValueError(f"devices[{idx}] must be an object")
                kind = item.get("kind", "cuda")
                if kind not in {"cuda", "npu", "cpu"}:
                    raise ValueError(f"devices[{idx}].kind must be cuda, npu or cpu")
                if int(item.get("total_vram_bytes", 0) or 0) < 0:
                    raise ValueError(f"devices[{idx}].total_vram_bytes must be >= 0")
        if self.device_indices is not None:
            if self.devices is not None:
                raise ValueError(
                    "devices and device_indices are mutually exclusive; "
                    "use one of them"
                )
            if not isinstance(self.device_indices, list) or not self.device_indices:
                raise ValueError(
                    "device_indices must be a non-empty list of unique "
                    "non-negative integers"
                )
            seen: set[int] = set()
            for idx, value in enumerate(self.device_indices):
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(
                        f"device_indices[{idx}] must be a non-negative integer"
                    )
                if value < 0:
                    raise ValueError(
                        f"device_indices[{idx}] must be >= 0"
                    )
                if value in seen:
                    raise ValueError(
                        f"device_indices contains duplicate index {value}"
                    )
                seen.add(value)


def host_mem_reserve_bytes(total_bytes: int, cfg: HostMemConfig) -> int:
    """Free-memory floor (reserve), NOT a per-task memory cap.

    reserve = max(reserve_gib GiB, reserve_ratio * total)
    Both lower bounds must hold; the larger one wins. It is not min() and not
    "5 GiB OR 5%" (either of which would only guarantee the smaller one).

    Examples (default 5 GiB / 5%):
      64 GiB total  -> max(5, 3.2)  = 5.0 GiB
      128 GiB total -> max(5, 6.4)  = 6.4 GiB
      512 GiB total -> max(5, 25.6) = 25.6 GiB
    """
    return max(int(cfg.reserve_gib * GIB), int(total_bytes * cfg.reserve_ratio))


def _resolve_path(value: str | Path, base: Path) -> Path:
    p = Path(value).expanduser()
    if not p.is_absolute():
        p = base / p
    return p.resolve()


def _resolve_sqlite_storage(storage: str, experiment_root: Path) -> str:
    """Make relative sqlite:/// paths absolute under the experiment root.

    SQLAlchemy's sqlite URL forms:
      sqlite:///relative.db
      sqlite:////absolute/path.db
      sqlite:///C:/absolute/path.db  (Windows)
    """
    prefix = "sqlite:///"
    if not storage.startswith(prefix):
        return storage
    rest = storage[len(prefix):]
    if not rest:
        return storage
    if rest.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", rest):
        return storage
    resolved = (experiment_root / rest).resolve()
    return prefix + resolved.as_posix()


def _load_raw(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        if yaml is None:
            raise RuntimeError("PyYAML is required to read YAML config files; use JSON or pip install pyyaml")
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("config root must be an object")
    return data


def load_config(path: str | Path) -> OrchestratorConfig:
    config_path = Path(path).expanduser().resolve()
    data = _load_raw(config_path)
    config_dir = config_path.parent

    # base_dir: null -> config file directory; relative -> config file dir;
    # absolute -> unchanged. All relative config paths use this base.
    base_raw = data.get("base_dir")
    if base_raw is None:
        base = config_dir.resolve()
    else:
        base_path = Path(str(base_raw)).expanduser()
        if not base_path.is_absolute():
            base_path = config_dir / base_path
        base = base_path.resolve()

    experiment_root = _resolve_path(data.get("experiment_root", "runs/default"), base)

    study_data = data.get("study") or {}
    study = StudyConfig(
        storage=_resolve_sqlite_storage(
            str(study_data.get("storage", "sqlite:///optuna.db")), experiment_root
        ),
        name=str(study_data.get("name", "default")),
        direction=str(study_data.get("direction", "maximize")),
        sampler_startup_trials=study_data.get("sampler_startup_trials"),
    )

    source_data = data.get("source") or {}
    source_sys_path: list[str] = []
    for entry in source_data.get("sys_path") or []:
        p = Path(str(entry)).expanduser()
        if not p.is_absolute():
            p = base / p
        source_sys_path.append(str(p.resolve()))
    source = SourceConfig(
        kind=str(source_data.get("kind", "optuna")),
        module=str(source_data.get("module", "examples.fake_search")),
        suggest=str(source_data.get("suggest", "suggest")),
        grid=str(source_data.get("grid", "grid")),
        build_task=str(source_data.get("build_task", "build_task")),
        family=str(source_data.get("family", "default")),
        config_format=str(source_data.get("config_format", "json")),
        replicates=int(source_data.get("replicates", 1)),
        sys_path=source_sys_path,
    )

    scheduler_data = data.get("scheduler") or {}
    max_running = scheduler_data.get("max_running")
    max_running_per_device = scheduler_data.get("max_running_per_device")
    scheduler = SchedulerConfig(
        placement_policy=str(scheduler_data.get("placement_policy", "least_loaded")),
        vram_reserve_mib=int(scheduler_data.get("vram_reserve_mib", 0)),
        max_running=int(max_running) if max_running is not None else None,
        max_running_per_device=(
            int(max_running_per_device)
            if max_running_per_device is not None
            else None
        ),
    )

    cold_data = data.get("cold_start") or {}
    cold_start = ColdStartConfig(
        enabled=bool(cold_data.get("enabled", True)),
        per_device=int(cold_data.get("per_device", 3)),
    )

    host_data = data.get("host_mem") or {}
    host_mem = HostMemConfig(
        reserve_gib=float(host_data.get("reserve_gib", 5.0)),
        reserve_ratio=float(host_data.get("reserve_ratio", 0.05)),
        hard_ratio=float(host_data.get("hard_ratio", 0.5)),
        samples_below_hard=int(host_data.get("samples_below_hard", 3)),
    )

    mon_data = data.get("monitor") or {}
    probe_data = mon_data.get("pid_probe") or {}
    probe_python = probe_data.get("python")
    pid_probe = PidProbeConfig(
        enabled=bool(probe_data.get("enabled", True)),
        attempts=int(probe_data.get("attempts", 3)),
        required_matches=int(probe_data.get("required_matches", 2)),
        hold_s=float(probe_data.get("hold_s", 5.0)),
        timeout_s=float(probe_data.get("timeout_s", 20.0)),
        memory_mib=int(probe_data.get("memory_mib", 256)),
        python=str(probe_python) if probe_python else None,
    )
    monitor = MonitorConfig(
        interval_s=float(mon_data.get("interval_s", 1.0)),
        flush_every_samples=int(mon_data.get("flush_every_samples", 5)),
        enable_gpu=bool(mon_data.get("enable_gpu", True)),
        pid_probe=pid_probe,
    )

    run_data = data.get("runner") or {}
    runner = RunnerConfig(
        result_filename=str(run_data.get("result_filename", "result.json")),
        default_timeout_s=run_data.get("default_timeout_s"),
        term_grace_s=float(run_data.get("term_grace_s", 5.0)),
    )

    pred_data = data.get("predictor") or {}
    predictor = PredictorConfig(
        default_host_mib=float(pred_data.get("default_host_mib", 1024.0)),
        default_vram_mib=float(pred_data.get("default_vram_mib", 1024.0)),
        safety_factor=float(pred_data.get("safety_factor", 1.15)),
    )

    dash_data = data.get("dashboard") or {}
    dashboard = DashboardConfig(
        enabled=bool(dash_data.get("enabled", True)),
        resource_host=str(dash_data.get("resource_host", "0.0.0.0")),
        resource_port=int(dash_data.get("resource_port", 8010)),
        hpo_host=str(dash_data.get("hpo_host", "0.0.0.0")),
        hpo_port=int(dash_data.get("hpo_port", 8011)),
        interval_s=float(dash_data.get("interval_s", 2.0)),
    )

    cfg = OrchestratorConfig(
        experiment_root=experiment_root,
        base_dir=base,
        study=study,
        source=source,
        scheduler=scheduler,
        cold_start=cold_start,
        host_mem=host_mem,
        monitor=monitor,
        runner=runner,
        predictor=predictor,
        dashboard=dashboard,
        target_trials=data.get("target_trials"),
        increment_trials=data.get("increment_trials"),
        count_mode=str(data.get("count_mode", "completed_running")),
        max_asked=data.get("max_asked"),
        max_pending=int(data.get("max_pending", 8)),
        max_outstanding=(
            int(data["max_outstanding"])
            if data.get("max_outstanding") is not None
            else None
        ),
        min_start_interval_s=float(data.get("min_start_interval_s", 0.0)),
        state_write_interval_s=float(data.get("state_write_interval_s", 2.0)),
        devices=data.get("devices"),
        device_indices=data.get("device_indices"),
    )
    cfg.validate()
    return cfg
