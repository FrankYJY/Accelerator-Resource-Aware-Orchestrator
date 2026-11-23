from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.config import (
    HostMemConfig,
    MonitorConfig,
    OrchestratorConfig,
    PidProbeConfig,
    SchedulerConfig,
    SourceConfig,
    StudyConfig,
    load_config,
)

REPO = Path(__file__).resolve().parents[1]


def test_yaml_example_loads_and_validates() -> None:
    cfg = load_config(REPO / "examples" / "config.example.yaml")
    assert cfg.source.kind == "optuna"
    assert cfg.source.config_format == "json"
    assert cfg.scheduler.placement_policy == "least_loaded"
    assert cfg.scheduler.vram_reserve_mib == 0
    assert cfg.scheduler.max_running is None
    assert cfg.scheduler.max_running_per_device is None
    assert cfg.max_pending == 2
    assert cfg.max_outstanding is None
    assert cfg.devices is None
    assert cfg.device_indices is None
    assert cfg.monitor.pid_probe.enabled is True
    assert cfg.monitor.pid_probe.attempts == 3
    assert cfg.monitor.pid_probe.required_matches == 2
    assert cfg.monitor.pid_probe.hold_s == 5.0
    assert cfg.cold_start.per_device == 1
    assert cfg.dashboard.resource_port == 8010
    assert cfg.dashboard.hpo_port == 8011
    assert cfg.study.storage.startswith("sqlite:///")
    assert "runs" in cfg.experiment_root.as_posix()


def test_grid_yaml_example_loads_and_validates() -> None:
    cfg = load_config(REPO / "examples" / "config.grid.example.yaml")
    assert cfg.source.kind == "grid"
    assert cfg.source.module == "examples.fake_grid"
    assert cfg.source.grid == "grid"
    assert cfg.source.replicates == 2
    assert cfg.scheduler.placement_policy == "least_loaded"
    assert cfg.scheduler.vram_reserve_mib == 0
    assert cfg.scheduler.max_running is None
    assert cfg.scheduler.max_running_per_device is None
    assert cfg.max_pending == 4
    assert cfg.max_outstanding is None
    assert cfg.devices is None
    assert cfg.device_indices is None
    assert cfg.monitor.pid_probe.enabled is True
    assert cfg.target_trials is None
    assert cfg.increment_trials is None


def test_invalid_count_mode(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(experiment_root=tmp_path, count_mode="bad")
    with pytest.raises(ValueError, match="count_mode"):
        cfg.validate()


def test_invalid_placement_policy(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(
        experiment_root=tmp_path,
        scheduler=SchedulerConfig(placement_policy="bad"),
    )
    with pytest.raises(ValueError, match="placement_policy"):
        cfg.validate()


def test_invalid_pid_probe_config(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(
        experiment_root=tmp_path,
        monitor=MonitorConfig(
            pid_probe=PidProbeConfig(attempts=3, required_matches=4)
        ),
    )
    with pytest.raises(ValueError, match="required_matches"):
        cfg.validate()


def test_invalid_vram_reserve(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(
        experiment_root=tmp_path,
        scheduler=SchedulerConfig(vram_reserve_mib=-1),
    )
    with pytest.raises(ValueError, match="vram_reserve"):
        cfg.validate()


def test_invalid_max_running(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(
        experiment_root=tmp_path,
        scheduler=SchedulerConfig(max_running=0),
    )
    with pytest.raises(ValueError, match="max_running"):
        cfg.validate()


def test_invalid_max_outstanding(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(experiment_root=tmp_path, max_outstanding=0)
    with pytest.raises(ValueError, match="max_outstanding"):
        cfg.validate()


def test_device_indices_valid(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(experiment_root=tmp_path, device_indices=[0, 1, 2, 5])
    cfg.validate()
    assert cfg.device_indices == [0, 1, 2, 5]


@pytest.mark.parametrize(
    ("indices", "match"),
    [
        ([], "non-empty"),
        ([-1], ">= 0"),
        ([0, 0], "duplicate"),
        ([True], "non-negative integer"),
        (["1"], "non-negative integer"),
        (1, "non-empty list"),
    ],
)
def test_invalid_device_indices(tmp_path: Path, indices, match: str) -> None:
    cfg = OrchestratorConfig(experiment_root=tmp_path, device_indices=indices)
    with pytest.raises(ValueError, match=match):
        cfg.validate()


def test_devices_and_device_indices_are_mutually_exclusive(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(
        experiment_root=tmp_path,
        devices=[{"device_id": "0"}],
        device_indices=[0],
    )
    with pytest.raises(ValueError, match="mutually exclusive"):
        cfg.validate()


def test_device_indices_load_from_yaml(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "experiment_root: runs/x\n"
        "device_indices: [0, 2, 5]\n",
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    assert cfg.device_indices == [0, 2, 5]


def test_invalid_config_format(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(
        experiment_root=tmp_path,
        source=SourceConfig(module="examples.fake_search", config_format="toml"),
    )
    with pytest.raises(ValueError, match="config_format"):
        cfg.validate()


def test_invalid_reserve_ratio(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(
        experiment_root=tmp_path,
        host_mem=HostMemConfig(reserve_ratio=1.5),
    )
    with pytest.raises(ValueError, match="reserve_ratio"):
        cfg.validate()


def test_target_and_increment_are_mutually_exclusive(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(
        experiment_root=tmp_path,
        target_trials=10,
        increment_trials=5,
    )
    with pytest.raises(ValueError, match="only one of"):
        cfg.validate()


def test_both_targets_null_is_unbounded(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(experiment_root=tmp_path)
    cfg.validate()
    assert cfg.target_trials is None
    assert cfg.increment_trials is None


def test_base_dir_resolves_relative_paths(tmp_path: Path) -> None:
    base = tmp_path / "workspace"
    base.mkdir()
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        """
base_dir: ./workspace
experiment_root: ./exp
source:
  module: adapter_pkg.adapter
  sys_path:
    - ./libs
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    assert cfg.base_dir == base.resolve()
    assert cfg.experiment_root == (base / "exp").resolve()
    assert cfg.source.sys_path == [str((base / "libs").resolve())]


def test_invalid_min_start_interval(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(experiment_root=tmp_path, min_start_interval_s=-0.1)
    with pytest.raises(ValueError, match="min_start_interval"):
        cfg.validate()


def test_invalid_direction(tmp_path: Path) -> None:
    cfg = OrchestratorConfig(
        experiment_root=tmp_path,
        study=StudyConfig(direction="maximise"),
    )
    with pytest.raises(ValueError, match="direction"):
        cfg.validate()
