from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

from orchestrator import pause
from orchestrator.config import (
    ColdStartConfig,
    HostMemConfig,
    MonitorConfig,
    OrchestratorConfig,
    RunnerConfig,
    SchedulerConfig,
    StudyConfig,
)
from orchestrator.predictor.history import HistoryPredictor
from orchestrator.scheduler.dispatcher import Dispatcher
from orchestrator.sources.fake import FakeTaskSource
from orchestrator.types import DeviceInfo, TaskSpec

REPO = Path(__file__).resolve().parents[1]
FAKE_TASK = REPO / "examples" / "fake_task.py"
CPU = DeviceInfo(device_id="cpu", index=0, name="cpu", kind="cpu", env_var="")


def _spec(root: Path, idx: int, *, sleep_s: float = 0.5) -> TaskSpec:
    workdir = root / "tasks" / f"t{idx}"
    workdir.mkdir(parents=True, exist_ok=True)
    config = {"sleep_s": sleep_s, "mem_mb": 0, "score": float(idx), "fail": False}
    config_path = workdir / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return TaskSpec(
        task_id=f"t{idx}",
        trial_id=str(idx),
        family="fake",
        command=[
            sys.executable,
            str(FAKE_TASK),
            "--config",
            str(config_path),
            "--result",
            str(workdir / "result.json"),
        ],
        workdir=workdir,
        config=config,
        result_path=workdir / "result.json",
        timeout_s=10.0,
    )


def _config(root: Path, *, target: int) -> OrchestratorConfig:
    return OrchestratorConfig(
        experiment_root=root,
        study=StudyConfig(),
        cold_start=ColdStartConfig(enabled=False, per_device=0),
        host_mem=HostMemConfig(reserve_gib=0.1, reserve_ratio=0.0),
        monitor=MonitorConfig(interval_s=0.05, flush_every_samples=1, enable_gpu=False),
        runner=RunnerConfig(default_timeout_s=10.0),
        scheduler=SchedulerConfig(max_running=1),
        increment_trials=target,
        max_pending=2,
        state_write_interval_s=0.05,
    )


def test_pause_stops_new_starts_and_running_finishes(tmp_path: Path) -> None:
    root = tmp_path / "exp_pause_running"
    config = _config(root, target=2)
    source = FakeTaskSource([_spec(root, 0, sleep_s=0.8), _spec(root, 1, sleep_s=0.2)])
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
        while time.time() < deadline and not (
            dispatcher.counts.running >= 1 and dispatcher.counts.asked >= 2
        ):
            time.sleep(0.02)
        assert dispatcher.counts.running >= 1
        assert dispatcher.counts.asked >= 2

        pause_path = root / "orchestrator" / "pause"
        pause_path.write_text("pause\n", encoding="utf-8")

        deadline = time.time() + 10.0
        while time.time() < deadline and not (
            dispatcher.paused and dispatcher.counts.running == 0
        ):
            time.sleep(0.02)
        assert dispatcher.paused is True
        assert dispatcher.counts.running == 0
        assert dispatcher.counts.completed == 1
        assert dispatcher.counts.asked == 2
        assert dispatcher.counts.cancelled == 0
        assert thread.is_alive()

        # Do not read state.json while the writer thread is active on Windows:
        # an open reader can make os.replace fail. Inspect the payload directly.
        state = dispatcher._state_payload()
        assert state["mode"] == "paused"
        assert state["paused"] is True
        assert state["stop_asking"] is False
        assert state["queue"]

        pause_path.unlink()
        thread.join(timeout=20.0)
        assert not thread.is_alive()
        assert dispatcher.counts.completed == 2
        assert dispatcher.counts.cancelled == 0
        state = json.loads((root / "orchestrator" / "state.json").read_text(encoding="utf-8"))
        assert state["mode"] == "done"
        assert state["paused"] is False
    finally:
        dispatcher.request_stop()
        thread.join(timeout=5.0)


def test_pause_before_start_blocks_asking_until_resume(tmp_path: Path) -> None:
    root = tmp_path / "exp_pause_start"
    (root / "orchestrator").mkdir(parents=True)
    pause_path = root / "orchestrator" / "pause"
    pause_path.write_text("pause\n", encoding="utf-8")

    config = _config(root, target=1)
    source = FakeTaskSource([_spec(root, 0, sleep_s=0.1)])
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
        time.sleep(0.5)
        assert dispatcher.paused is True
        assert source.asked == 0
        assert dispatcher.counts.running == 0
        assert thread.is_alive()

        pause_path.unlink()
        thread.join(timeout=20.0)
        assert not thread.is_alive()
        assert source.asked == 1
        assert dispatcher.counts.completed == 1
    finally:
        dispatcher.request_stop()
        thread.join(timeout=5.0)


def test_drain_overrides_pause_for_existing_queue(tmp_path: Path) -> None:
    root = tmp_path / "exp_pause_drain"
    config = _config(root, target=2)
    source = FakeTaskSource([_spec(root, 0, sleep_s=0.6), _spec(root, 1, sleep_s=0.1)])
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
        while time.time() < deadline and not (
            dispatcher.counts.running >= 1 and dispatcher.counts.asked >= 2
        ):
            time.sleep(0.02)
        assert dispatcher.counts.running >= 1
        (root / "orchestrator" / "pause").write_text("pause\n", encoding="utf-8")
        (root / "orchestrator" / "drain").write_text("drain\n", encoding="utf-8")
        thread.join(timeout=20.0)
        assert not thread.is_alive()
        assert dispatcher.counts.completed == 2
        assert dispatcher.counts.cancelled == 0
        state = json.loads((root / "orchestrator" / "state.json").read_text(encoding="utf-8"))
        assert state["mode"] == "done"
        assert state["stop_asking"] is True
    finally:
        dispatcher.request_stop()
        thread.join(timeout=5.0)


def test_pause_cli_create_status_resume(tmp_path: Path, capsys) -> None:
    root = tmp_path / "exp_pause_cli"
    root.mkdir()
    assert pause.main(["--root", str(root)]) == 0
    path = root / "orchestrator" / "pause"
    assert path.exists()

    assert pause.main(["--root", str(root), "--status"]) == 0
    output = capsys.readouterr().out
    assert "present" in output

    assert pause.main(["--root", str(root), "--resume"]) == 0
    assert not path.exists()

    # Idempotent resume.
    assert pause.main(["--root", str(root), "--resume"]) == 0

    assert pause.main(["--root", str(root)]) == 0
    assert path.exists()


def test_pause_cli_with_config_anchor(tmp_path: Path) -> None:
    root = tmp_path / "runs" / "exp"
    root.mkdir(parents=True)
    config = tmp_path / "config.yaml"
    config.write_text(f"experiment_root: {str(root)!r}\n", encoding="utf-8")
    assert pause.main(["--config", str(config)]) == 0
    assert (root / "orchestrator" / "pause").exists()


def test_pause_cli_invalid_root(tmp_path: Path) -> None:
    assert pause.main(["--root", str(tmp_path / "missing")]) == 1
    assert pause.main([]) == 1
