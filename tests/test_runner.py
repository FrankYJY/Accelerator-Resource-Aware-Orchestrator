from __future__ import annotations

import json
import queue
import sys
import time
from pathlib import Path

from orchestrator.config import MonitorConfig, RunnerConfig
from orchestrator.runner.runner import Runner
from orchestrator.types import DeviceInfo, TaskResult, TaskStatus, TaskSpec

REPO = Path(__file__).resolve().parents[1]
FAKE_TASK = REPO / "examples" / "fake_task.py"
CPU = DeviceInfo(device_id="cpu", index=0, name="cpu", kind="cpu", env_var="")


def make_spec(tmp_path: Path, *, sleep_s: float = 0.2, timeout_s: float = 10.0) -> TaskSpec:
    workdir = tmp_path / "task"
    workdir.mkdir(parents=True, exist_ok=True)
    config = {"sleep_s": sleep_s, "mem_mb": 8, "score": 0.5, "fail": False}
    config_path = workdir / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    result_path = workdir / "result.json"
    return TaskSpec(
        task_id="t1",
        family="fake",
        command=[sys.executable, str(FAKE_TASK), "--config", str(config_path), "--result", str(result_path)],
        workdir=workdir,
        config=config,
        result_path=result_path,
        timeout_s=timeout_s,
    )


def run_task(spec: TaskSpec) -> TaskResult:
    q: "queue.Queue[TaskResult]" = queue.Queue()
    runner = Runner(
        spec=spec,
        device=CPU,
        runner_config=RunnerConfig(default_timeout_s=10.0),
        monitor_config=MonitorConfig(interval_s=0.1, flush_every_samples=1),
        result_queue=q,
        gpu=None,
    )
    runner.start()
    result = q.get(timeout=20)
    runner.join(timeout=5)
    return result


def test_runner_success(tmp_path: Path) -> None:
    result = run_task(make_spec(tmp_path))
    assert result.status == TaskStatus.SUCCEEDED, result.error_message
    assert result.objectives == (0.5,)
    assert result.exit_code == 0
    assert result.resource_summary is not None
    assert result.resource_summary["sample_count"] >= 1
    assert (tmp_path / "task" / "resource_monitor" / "summary.json").exists()
    assert (tmp_path / "task" / "resource_monitor" / "meta.json").exists()


def test_runner_uses_cwd_separate_from_workdir(tmp_path: Path) -> None:
    workdir = tmp_path / "out"
    run_dir = tmp_path / "run"
    workdir.mkdir()
    run_dir.mkdir()
    code = (
        "import json, os, pathlib;"
        "pathlib.Path(os.environ['ORCH_WORKDIR'], 'cwd.txt').write_text(os.getcwd());"
        "pathlib.Path(os.environ['ORCH_RESULT_PATH']).write_text("
        "json.dumps({'status':'ok','objectives':[1.0]}))"
    )
    spec = TaskSpec(
        task_id="cwd-test",
        family="fake",
        command=[sys.executable, "-c", code],
        workdir=workdir,
        cwd=run_dir,
        config={},
        result_path=workdir / "result.json",
        timeout_s=10,
    )
    result = run_task(spec)
    assert result.status == TaskStatus.SUCCEEDED, result.error_message
    recorded = Path((workdir / "cwd.txt").read_text(encoding="utf-8"))
    assert recorded.resolve() == run_dir.resolve()


def test_runner_prefers_task_self_reported_vram(tmp_path: Path) -> None:
    workdir = tmp_path / "self-report"
    workdir.mkdir()
    code = (
        "import json, os, pathlib;"
        "report = pathlib.Path(os.environ['ORCH_SELF_REPORT_PATH']);"
        "report.parent.mkdir(parents=True, exist_ok=True);"
        "report.write_text(json.dumps({'peak_vram': 123456}), encoding='utf-8');"
        "pathlib.Path(os.environ['ORCH_RESULT_PATH']).write_text("
        "json.dumps({'status': 'ok', 'objectives': [1.0]}), encoding='utf-8')"
    )
    spec = TaskSpec(
        task_id="self-report",
        family="fake",
        command=[sys.executable, "-c", code],
        workdir=workdir,
        config={},
        result_path=workdir / "result.json",
        timeout_s=10,
    )
    result = run_task(spec)
    assert result.status == TaskStatus.SUCCEEDED, result.error_message
    assert result.resource_summary is not None
    vram = result.resource_summary["vram_bytes"]
    assert vram["peak"] == 123456
    assert vram["source"] == "self_report"
    summary = json.loads((workdir / "resource_monitor" / "summary.json").read_text(encoding="utf-8"))
    assert summary["vram_bytes"]["peak"] == 123456


def test_runner_self_report_preserves_host_summary(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    monitor_dir = spec.workdir / "resource_monitor"
    monitor_dir.mkdir(parents=True, exist_ok=True)
    (monitor_dir / "self_report.json").write_text(
        json.dumps({"peak_vram": 123}), encoding="utf-8"
    )
    runner = Runner(
        spec=spec,
        device=CPU,
        runner_config=RunnerConfig(default_timeout_s=10.0),
        monitor_config=MonitorConfig(interval_s=0.1, flush_every_samples=1),
        result_queue=queue.Queue(),
        gpu=None,
    )
    merged = runner._merge_self_report(
        {
            "host_mem_bytes": {"peak": 456, "source": "pss"},
            "vram_bytes": {"peak": 10, "source": "nvml_delta"},
        }
    )
    assert merged is not None
    assert merged["host_mem_bytes"]["peak"] == 456
    assert merged["vram_bytes"]["peak"] == 123
    assert merged["vram_bytes"]["source"] == "self_report"


def test_runner_keeps_verified_pid_over_self_report(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    monitor_dir = spec.workdir / "resource_monitor"
    monitor_dir.mkdir(parents=True, exist_ok=True)
    (monitor_dir / "self_report.json").write_text(
        json.dumps({"peak_vram": 123}), encoding="utf-8"
    )
    runner = Runner(
        spec=spec,
        device=CPU,
        runner_config=RunnerConfig(default_timeout_s=10.0),
        monitor_config=MonitorConfig(interval_s=0.1, flush_every_samples=1),
        result_queue=queue.Queue(),
        gpu=None,
    )
    merged = runner._merge_self_report(
        {"vram_bytes": {"peak": 500, "source": "pid"}}
    )
    assert merged is not None
    assert merged["vram_bytes"]["peak"] == 500
    assert merged["vram_bytes"]["source"] == "pid"
    assert merged["vram_bytes"]["self_report_peak"] == 123


def test_runner_timeout(tmp_path: Path) -> None:
    started = time.time()
    result = run_task(make_spec(tmp_path, sleep_s=5.0, timeout_s=0.4))
    assert result.status == TaskStatus.TIMEOUT
    assert time.time() - started < 4.0
