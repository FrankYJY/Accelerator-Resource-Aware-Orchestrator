from __future__ import annotations

from pathlib import Path

from orchestrator.config import SourceConfig, StudyConfig
from orchestrator.sources.grid_source import GridTaskSource
from orchestrator.types import TaskResult, TaskStatus


def _source(tmp_path: Path, *, replicates: int = 1, name: str = "grid") -> GridTaskSource:
    return GridTaskSource(
        study_config=StudyConfig(
            storage="sqlite:///" + (tmp_path / f"{name}.db").as_posix(),
            name=name,
            direction="maximize",
        ),
        source_config=SourceConfig(
            kind="grid",
            module="examples.fake_grid",
            grid="grid",
            build_task="build_task",
            family="fake",
            replicates=replicates,
        ),
        experiment_root=tmp_path / f"exp_{name}",
        base_dir=tmp_path,
    )


def test_grid_source_records_fixed_trials_and_layout(tmp_path: Path) -> None:
    source = _source(tmp_path, replicates=2)
    assert source.total_trials == 6

    spec = source.ask()
    assert spec is not None
    assert spec.experiment_dir is not None
    assert spec.experiment_dir.parent.name == "tasks"
    assert spec.workdir.name == ".orchestrator"
    trial = source.study.trials[0]
    assert trial.user_attrs["phase"] == "grid"
    assert trial.user_attrs["replicate"] == 0
    assert trial.user_attrs["grid_key"] == 0
    assert trial.params["sleep_s"] == 0.3

    source.tell(
        TaskResult(
            task_id=spec.task_id,
            status=TaskStatus.SUCCEEDED,
            objectives=(0.9,),
            trial_id=spec.trial_id,
            family=spec.family,
        )
    )
    assert source.study.trials[0].state.name == "COMPLETE"
    assert source.study.trials[0].value == 0.9
    source.close()


def test_grid_source_resume_skips_covered_cells(tmp_path: Path) -> None:
    first = _source(tmp_path, replicates=2, name="resume")
    spec = first.ask()
    assert spec is not None
    first.tell(
        TaskResult(
            task_id=spec.task_id,
            status=TaskStatus.SUCCEEDED,
            objectives=(0.1,),
            trial_id=spec.trial_id,
            family=spec.family,
        )
    )
    first.close()

    second = _source(tmp_path, replicates=2, name="resume")
    assert len(second.study.trials) == 1
    next_spec = second.ask()
    assert next_spec is not None
    assert next_spec.task_id != spec.task_id
    second.close()


def test_grid_source_fail_running_is_covered(tmp_path: Path) -> None:
    first = _source(tmp_path, replicates=1, name="stale_grid")
    spec = first.ask()
    assert spec is not None
    assert first.fail_running_trials() == 1
    assert first.study.trials[0].state.name == "FAIL"
    first.close()

    second = _source(tmp_path, replicates=1, name="stale_grid")
    next_spec = second.ask()
    assert next_spec is not None
    assert next_spec.task_id != spec.task_id
    second.close()
