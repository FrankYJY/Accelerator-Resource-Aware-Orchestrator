from __future__ import annotations

from pathlib import Path

from orchestrator.config import SourceConfig, StudyConfig
from orchestrator.sources.optuna_source import OptunaTaskSource
from orchestrator.types import TaskResult, TaskStatus


def _storage(tmp_path: Path) -> str:
    return "sqlite:///" + (tmp_path / "optuna.db").as_posix()


def test_ask_and_tell(tmp_path: Path) -> None:
    source = OptunaTaskSource(
        study_config=StudyConfig(
            storage=_storage(tmp_path),
            name="test",
            direction="maximize",
            sampler_startup_trials=4,
        ),
        source_config=SourceConfig(module="examples.fake_search", family="fake"),
        experiment_root=tmp_path / "exp",
    )
    spec = source.ask()
    assert spec is not None
    assert spec.command
    assert spec.trial_id == "0"
    assert spec.experiment_dir is not None
    assert spec.experiment_dir.parent.name == "tasks"
    assert spec.workdir.name == ".orchestrator"
    assert spec.workdir == spec.experiment_dir / ".orchestrator"
    result = TaskResult(
        task_id=spec.task_id,
        status=TaskStatus.SUCCEEDED,
        objectives=(0.75,),
        trial_id=spec.trial_id,
        family=spec.family,
    )
    source.tell(result)
    assert source.study.trials[0].state.name == "COMPLETE"
    assert source.study.trials[0].value == 0.75

    spec2 = source.ask()
    assert spec2 is not None
    source.tell(
        TaskResult(
            task_id=spec2.task_id,
            status=TaskStatus.SKIPPED_NEVER_FITS,
            trial_id=spec2.trial_id,
            family=spec2.family,
        )
    )
    assert source.study.trials[1].state.name == "PRUNED"
    source.close()


def test_fail_running_trials(tmp_path: Path) -> None:
    source = OptunaTaskSource(
        study_config=StudyConfig(
            storage=_storage(tmp_path),
            name="stale",
            direction="maximize",
        ),
        source_config=SourceConfig(module="examples.fake_search", family="fake"),
        experiment_root=tmp_path / "exp",
    )
    first = source.ask()
    second = source.ask()
    assert first is not None and second is not None
    assert source.fail_running_trials() == 2
    assert all(t.state.name == "FAIL" for t in source.study.trials)
    source.close()
