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
    RunnerConfig,
    StudyConfig,
)
from orchestrator.predictor.history import HistoryPredictor
from orchestrator.scheduler.dispatcher import Dispatcher
from orchestrator.sources.fake import FakeTaskSource
from orchestrator.types import DeviceInfo, TaskSpec

REPO = Path(__file__).resolve().parents[1]
FAKE_TASK = REPO / "examples" / "fake_task.py"
CPU = DeviceInfo(device_id="cpu", index=0, name="cpu", kind="cpu", env_var="")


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
