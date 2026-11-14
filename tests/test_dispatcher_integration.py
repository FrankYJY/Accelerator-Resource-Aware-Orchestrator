from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

from orchestrator.config import (
    ColdStartConfig,
    HostMemConfig,
    MonitorConfig,
    OrchestratorConfig,
    PredictorConfig,
    RunnerConfig,
    SchedulerConfig,
    SourceConfig,
    StudyConfig,
)
from orchestrator.predictor.history import HistoryPredictor
from orchestrator.scheduler.dispatcher import Dispatcher
from orchestrator.sources.fake import FakeTaskSource
from orchestrator.sources.grid_source import GridTaskSource
from orchestrator.types import DeviceInfo, TaskSpec

REPO = Path(__file__).resolve().parents[1]
FAKE_TASK = REPO / "examples" / "fake_task.py"
CPU = DeviceInfo(device_id="cpu", index=0, name="cpu", kind="cpu", env_var="")


def _max_concurrency(rows: list[dict], device_id: str | None = None) -> int:
    events: list[tuple[float, int]] = []
    for row in rows:
        if device_id is not None and row.get("device_id") != device_id:
            continue
        started = row.get("started_at")
        ended = row.get("ended_at")
        if started is None or ended is None:
            continue
        events.append((float(started), 1))
        events.append((float(ended), -1))
    events.sort(key=lambda item: (item[0], item[1]))
    current = maximum = 0
    for _, delta in events:
        current += delta
        maximum = max(maximum, current)
    return maximum


def _read_index(root: Path) -> list[dict]:
    path = root / "resource_monitor" / "index.jsonl"
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _spec(root: Path, idx: int) -> TaskSpec:
    workdir = root / "tasks" / f"t{idx}"
    workdir.mkdir(parents=True, exist_ok=True)
    config = {"sleep_s": 0.2, "mem_mb": 8, "score": float(idx), "fail": False}
    config_path = workdir / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    result_path = workdir / "result.json"
    return TaskSpec(
        task_id=f"t{idx}",
        trial_id=str(idx),
        family="fake",
        command=[sys.executable, str(FAKE_TASK), "--config", str(config_path), "--result", str(result_path)],
        workdir=workdir,
        config=config,
        result_path=result_path,
        timeout_s=10.0,
    )


def test_cold_start_runs_task_with_default_vram_estimate(tmp_path: Path) -> None:
    """During phase A even a task whose default VRAM estimate exceeds the
    CPU pseudo-device capacity must run (never-fits filtering starts later)."""
    root = tmp_path / "exp_cold"
    config = OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        cold_start=ColdStartConfig(enabled=True, per_device=1),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        target_trials=1,
        count_mode="completed_running",
        max_pending=1,
        state_write_interval_s=0.1,
    )
    source = FakeTaskSource([_spec(root, 0)])
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[CPU],
        gpu=None,
    )
    dispatcher.run()
    assert dispatcher.counts.completed == 1
    assert dispatcher.counts.skipped == 0
    assert dispatcher.ledger.snapshot()["reservations"] == []


def test_startup_removes_stale_drain_file(tmp_path: Path) -> None:
    root = tmp_path / "exp_stale_drain"
    config = OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        target_trials=1,
        max_pending=1,
        state_write_interval_s=0.1,
    )
    drain = root / "orchestrator" / "drain"
    drain.parent.mkdir(parents=True)
    drain.write_text("stale", encoding="utf-8")
    source = FakeTaskSource([_spec(root, 0)])
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[CPU],
        gpu=None,
    )
    dispatcher.run()
    assert dispatcher.counts.completed == 1
    assert drain.exists() is False
    state = json.loads((root / "orchestrator" / "state.json").read_text(encoding="utf-8"))
    assert state["mode"] == "done"


def test_drain_finishes_running_and_queued_without_cancel(tmp_path: Path) -> None:
    root = tmp_path / "exp_drain"
    config = OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        scheduler=SchedulerConfig(max_running=1),
        increment_trials=3,
        max_pending=1,
        state_write_interval_s=0.1,
    )
    source = FakeTaskSource([_spec(root, i) for i in range(3)])
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[CPU],
        gpu=None,
    )
    thread = threading.Thread(target=dispatcher.run, daemon=True)
    thread.start()
    try:
        deadline = time.time() + 5.0
        while time.time() < deadline and dispatcher.counts.running < 1:
            time.sleep(0.02)
        assert dispatcher.counts.running >= 1
        drain = root / "orchestrator" / "drain"
        drain.write_text("drain", encoding="utf-8")
        thread.join(timeout=20.0)
        assert not thread.is_alive()
        assert source.asked < 3
        assert dispatcher.counts.cancelled == 0
        assert dispatcher.counts.completed == source.asked
        assert drain.exists() is True
        state = json.loads((root / "orchestrator" / "state.json").read_text(encoding="utf-8"))
        assert state["mode"] == "done"
        assert state["stop_asking"] is True
    finally:
        dispatcher.request_stop()
        thread.join(timeout=5.0)


def test_max_running_caps_global_concurrency(tmp_path: Path) -> None:
    root = tmp_path / "exp_max_running"
    config = OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        scheduler=SchedulerConfig(max_running=1),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        increment_trials=3,
        count_mode="completed_running",
        max_pending=3,
        state_write_interval_s=0.1,
    )
    source = FakeTaskSource([_spec(root, i) for i in range(3)])
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[CPU],
        gpu=None,
    )
    dispatcher.run()
    rows = _read_index(root)
    assert len(rows) == 3
    assert _max_concurrency(rows) <= 1
    state = json.loads((root / "orchestrator" / "state.json").read_text(encoding="utf-8"))
    assert state["scheduler"]["max_running"] == 1


def test_max_outstanding_caps_queued_plus_running(tmp_path: Path) -> None:
    root = tmp_path / "exp_max_outstanding"
    config = OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        scheduler=SchedulerConfig(max_running=1),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        increment_trials=4,
        max_pending=5,
        max_outstanding=2,
        state_write_interval_s=0.1,
    )
    source = FakeTaskSource([_spec(root, i) for i in range(4)])
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[CPU],
        gpu=None,
    )
    thread = threading.Thread(target=dispatcher.run, daemon=True)
    thread.start()
    max_seen = 0
    try:
        while thread.is_alive():
            max_seen = max(max_seen, dispatcher._outstanding_count())
            time.sleep(0.01)
        thread.join(timeout=5.0)
    finally:
        dispatcher.request_stop()
        thread.join(timeout=5.0)
    assert max_seen <= 2
    assert dispatcher.counts.completed == 4
    state = json.loads((root / "orchestrator" / "state.json").read_text(encoding="utf-8"))
    assert state["max_outstanding"] == 2


def test_max_running_per_device_caps_per_card(tmp_path: Path) -> None:
    root = tmp_path / "exp_max_per_device"
    config = OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        scheduler=SchedulerConfig(max_running_per_device=1),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        increment_trials=4,
        count_mode="completed_running",
        max_pending=4,
        state_write_interval_s=0.1,
    )
    source = FakeTaskSource([_spec(root, i) for i in range(4)])
    device0 = DeviceInfo(device_id="cpu0", index=0, name="cpu0", kind="cpu", env_var="")
    device1 = DeviceInfo(device_id="cpu1", index=1, name="cpu1", kind="cpu", env_var="")
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[device0, device1],
        gpu=None,
    )
    dispatcher.run()
    rows = _read_index(root)
    assert len(rows) == 4
    assert _max_concurrency(rows, "cpu0") <= 1
    assert _max_concurrency(rows, "cpu1") <= 1
    assert _max_concurrency(rows) <= 2
    state = json.loads((root / "orchestrator" / "state.json").read_text(encoding="utf-8"))
    assert state["scheduler"]["max_running_per_device"] == 1


def test_grid_source_runs_with_ramp(tmp_path: Path) -> None:
    root = tmp_path / "exp_grid_run"
    db = tmp_path / "grid_run.db"
    config = OrchestratorConfig(
        experiment_root=root,
        base_dir=tmp_path,
        study=StudyConfig(
            storage="sqlite:///" + db.as_posix(),
            name="grid_run",
            direction="maximize",
        ),
        source=SourceConfig(
            kind="grid",
            module="examples.fake_grid",
            grid="grid",
            build_task="build_task",
            family="fake",
            replicates=1,
        ),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        target_trials=None,
        increment_trials=None,
        max_pending=4,
        state_write_interval_s=0.1,
    )
    source = GridTaskSource(
        study_config=config.study,
        source_config=config.source,
        experiment_root=root,
        base_dir=tmp_path,
    )
    cpu0 = DeviceInfo(device_id="cpu0", index=0, name="cpu0", kind="cpu", env_var="")
    cpu1 = DeviceInfo(device_id="cpu1", index=1, name="cpu1", kind="cpu", env_var="")
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[cpu0, cpu1],
        gpu=None,
    )
    dispatcher.run()
    assert dispatcher.counts.completed == 3
    assert source.total_trials == 3
    assert all(t.state.name == "COMPLETE" for t in source.study.trials)
    state = json.loads((root / "orchestrator" / "state.json").read_text(encoding="utf-8"))
    assert state["target_mode"] == "source"
    assert state["scheduler"]["placement_policy"] == "least_loaded"
    assert state["scheduler"]["ramp_one_per_device"] is True
    assert state["scheduler"]["ramp_done"] is True
    assert dispatcher.ledger.snapshot()["reservations"] == []
    source.close()


def test_grid_source_uses_cold_start_when_enabled(tmp_path: Path) -> None:
    root = tmp_path / "exp_grid_cold"
    db = tmp_path / "grid_cold.db"
    config = OrchestratorConfig(
        experiment_root=root,
        base_dir=tmp_path,
        study=StudyConfig(
            storage="sqlite:///" + db.as_posix(),
            name="grid_cold",
            direction="maximize",
        ),
        source=SourceConfig(
            kind="grid",
            module="examples.fake_grid",
            grid="grid",
            build_task="build_task",
            family="fake",
            replicates=1,
        ),
        cold_start=ColdStartConfig(enabled=True, per_device=1),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        target_trials=None,
        increment_trials=None,
        max_pending=4,
        state_write_interval_s=0.1,
    )
    source = GridTaskSource(
        study_config=config.study,
        source_config=config.source,
        experiment_root=root,
        base_dir=tmp_path,
    )
    cpu0 = DeviceInfo(device_id="cpu0", index=0, name="cpu0", kind="cpu", env_var="")
    cpu1 = DeviceInfo(device_id="cpu1", index=1, name="cpu1", kind="cpu", env_var="")
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[cpu0, cpu1],
        gpu=None,
    )
    assert dispatcher.cold_start_active is True
    assert dispatcher.ramp_one_per_device is False
    dispatcher.run()
    assert dispatcher.counts.completed == 3
    assert all(t.state.name == "COMPLETE" for t in source.study.trials)
    state = json.loads((root / "orchestrator" / "state.json").read_text(encoding="utf-8"))
    assert state["scheduler"]["ramp_one_per_device"] is False
    assert state["cold_start"]["active"] is False
    source.close()


def test_grid_cold_start_still_skips_never_fits(tmp_path: Path) -> None:
    """A grid cell that cannot fit on an empty system is PRUNED even during
    cold start; grid cold start does not force a doomed launch."""
    root = tmp_path / "exp_grid_cold_skip"
    db = tmp_path / "grid_cold_skip.db"
    config = OrchestratorConfig(
        experiment_root=root,
        base_dir=tmp_path,
        study=StudyConfig(
            storage="sqlite:///" + db.as_posix(),
            name="grid_cold_skip",
            direction="maximize",
        ),
        source=SourceConfig(
            kind="grid",
            module="examples.fake_grid",
            grid="grid",
            build_task="build_task",
            family="fake",
            replicates=1,
        ),
        cold_start=ColdStartConfig(enabled=True, per_device=1),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        predictor=PredictorConfig(default_host_mib=10**9),
        target_trials=None,
        increment_trials=None,
        max_pending=4,
        state_write_interval_s=0.1,
    )
    source = GridTaskSource(
        study_config=config.study,
        source_config=config.source,
        experiment_root=root,
        base_dir=tmp_path,
    )
    cpu = DeviceInfo(device_id="cpu", index=0, name="cpu", kind="cpu", env_var="")
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[cpu],
        gpu=None,
    )
    dispatcher.run()
    assert dispatcher.counts.skipped == 3
    assert dispatcher.counts.completed == 0
    assert all(t.state.name == "PRUNED" for t in source.study.trials)
    source.close()


def test_cumulative_target_uses_study_baseline(tmp_path: Path) -> None:
    root = tmp_path / "exp_cumulative"
    config = OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        target_trials=5,
        increment_trials=None,
        count_mode="completed_running",
        max_pending=2,
        state_write_interval_s=0.1,
    )
    source = FakeTaskSource(
        [_spec(root, i) for i in range(3)],
        baseline_completed=2,
    )
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[CPU],
        gpu=None,
    )
    dispatcher.run()
    assert dispatcher.counts.completed == 3
    assert len(source.told) == 3


def test_min_start_interval_spaces_task_starts(tmp_path: Path) -> None:
    root = tmp_path / "exp_interval"
    interval = 0.35
    config = OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        target_trials=3,
        count_mode="completed_running",
        max_pending=3,
        min_start_interval_s=interval,
        state_write_interval_s=0.1,
    )
    source = FakeTaskSource([_spec(root, i) for i in range(3)])
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=HistoryPredictor(config.predictor, root),
        devices=[CPU],
        gpu=None,
    )
    thread = threading.Thread(target=dispatcher.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while time.time() < deadline and len(source.told) < 3:
        time.sleep(0.05)
    if thread.is_alive():
        dispatcher.request_stop()
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert len(source.told) == 3

    decisions = [
        json.loads(line)
        for line in (root / "orchestrator" / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    admits = [row for row in decisions if row.get("state") == "admit_now"]
    assert len(admits) >= 3
    starts = [float(row["ts"]) for row in admits]
    diffs = [b - a for a, b in zip(starts, starts[1:])]
    assert all(d >= interval - 0.05 for d in diffs), diffs


def test_dispatcher_runs_three_tasks(tmp_path: Path) -> None:
    root = tmp_path / "exp"
    config = OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.1, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        target_trials=3,
        count_mode="completed_running",
        max_pending=2,
        state_write_interval_s=0.1,
    )
    source = FakeTaskSource([_spec(root, i) for i in range(3)])
    predictor = HistoryPredictor(config.predictor, root)
    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=predictor,
        devices=[CPU],
        gpu=None,
    )
    thread = threading.Thread(target=dispatcher.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while time.time() < deadline and len(source.told) < 3:
        time.sleep(0.1)
    if thread.is_alive():
        dispatcher.request_stop()
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert len(source.told) == 3
    assert all(r.status.value == "succeeded" for r in source.told), [r.error_message for r in source.told]
    assert dispatcher.counts.completed == 3
    assert (root / "orchestrator" / "state.json").exists()
    assert (root / "resource_monitor" / "index.jsonl").exists()
