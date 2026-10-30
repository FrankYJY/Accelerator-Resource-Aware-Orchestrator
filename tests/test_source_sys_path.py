from __future__ import annotations

from pathlib import Path

from orchestrator.config import SourceConfig, StudyConfig, load_config
from orchestrator.sources.optuna_source import OptunaTaskSource
from orchestrator.types import TaskResult, TaskStatus


def _write_adapter(root: Path) -> Path:
    pkg = root / "adapter_pkg"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "adapter.py").write_text(
        """
from orchestrator.types import TaskSpec

def suggest(trial):
    return {"x": trial.suggest_int("x", 0, 1)}

def build_task(*, trial_number, params, task_id, workdir, experiment_dir, config_path):
    return TaskSpec(
        task_id=task_id,
        trial_id=str(trial_number),
        family="tmp",
        command=["true"],
        workdir=workdir,
        experiment_dir=experiment_dir,
        config=dict(params),
    )
""",
        encoding="utf-8",
    )
    return pkg


def test_source_sys_path_imports_adapter(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_adapter(root)
    db = tmp_path / "optuna.db"
    source = OptunaTaskSource(
        study_config=StudyConfig(storage="sqlite:///" + db.as_posix(), name="syspath"),
        source_config=SourceConfig(
            module="adapter_pkg.adapter",
            sys_path=[str(root)],
            family="tmp",
        ),
        experiment_root=tmp_path / "exp",
    )
    spec = source.ask()
    assert spec is not None
    source.tell(
        TaskResult(
            task_id=spec.task_id,
            status=TaskStatus.SUCCEEDED,
            objectives=(1.0,),
            trial_id=spec.trial_id,
            family=spec.family,
        )
    )
    assert source.study.trials[0].state.name == "COMPLETE"
    source.close()


def test_load_config_resolves_relative_sys_path(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        """
experiment_root: ./exp
source:
  module: adapter_pkg.adapter
  sys_path:
    - ./proj
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    assert cfg.source.sys_path == [str(project.resolve())]
