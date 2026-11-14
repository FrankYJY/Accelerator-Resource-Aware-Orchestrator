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
    assert getattr(source.study.sampler, "_constant_liar", False) is True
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


def test_concurrent_asks_keep_categorical_space_diverse(tmp_path: Path) -> None:
    """Offline replay: 21 completed + 35 concurrent asks should not collapse.

    TPE cannot see RUNNING trials unless constant_liar is enabled; without it
    a pure categorical space repeats the same configuration for most asks.
    """
    adapter = tmp_path / "categorical_adapter.py"
    adapter.write_text(
        "from orchestrator.types import TaskSpec\n"
        "\n"
        "\n"
        "def suggest(trial):\n"
        "    return {\n"
        "        'model': trial.suggest_categorical('model', ['a', 'b', 'c']),\n"
        "        'optimizer': trial.suggest_categorical('optimizer', ['sgd', 'adam', 'adamw']),\n"
        "        'lr': trial.suggest_categorical('lr', [1e-4, 3e-4, 1e-3, 3e-3]),\n"
        "        'batch': trial.suggest_categorical('batch', [16, 32, 64]),\n"
        "        'scheduler': trial.suggest_categorical('scheduler', ['none', 'cosine', 'step']),\n"
        "        'aug': trial.suggest_categorical('aug', [0, 1]),\n"
        "    }\n"
        "\n"
        "\n"
        "def build_task(*, trial_number, params, task_id, workdir, experiment_dir, config_path):\n"
        "    return TaskSpec(\n"
        "        task_id=task_id,\n"
        "        trial_id=str(trial_number),\n"
        "        family='categorical',\n"
        "        command=['true'],\n"
        "        workdir=workdir,\n"
        "        experiment_dir=experiment_dir,\n"
        "    )\n",
        encoding="utf-8",
    )
    source = OptunaTaskSource(
        study_config=StudyConfig(
            storage=_storage(tmp_path),
            name="categorical-diversity",
            direction="maximize",
        ),
        source_config=SourceConfig(
            module="categorical_adapter",
            family="categorical",
            sys_path=[str(tmp_path)],
        ),
        experiment_root=tmp_path / "exp",
    )
    for _ in range(21):
        spec = source.ask()
        assert spec is not None
        source.tell(
            TaskResult(
                task_id=spec.task_id,
                status=TaskStatus.SUCCEEDED,
                objectives=(0.5,),
                trial_id=spec.trial_id,
                family=spec.family,
            )
        )
    for _ in range(35):
        assert source.ask() is not None

    configs = {tuple(sorted(trial.params.items())) for trial in source.study.trials}
    assert len(source.study.trials) == 56
    assert len(configs) >= 30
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
