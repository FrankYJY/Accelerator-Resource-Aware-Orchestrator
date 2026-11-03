from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from ..config import SourceConfig
from ..types import TaskSpec
from ..utils import atomic_write_json, ensure_dir


def write_config(path: Path, params: dict[str, Any], config_format: str) -> None:
    if config_format == "yaml":
        try:
            import yaml
        except ImportError as exc:
            raise RuntimeError("PyYAML is required for source.config_format=yaml") from exc
        ensure_dir(path.parent)
        path.write_text(
            yaml.safe_dump(params, allow_unicode=True, sort_keys=True),
            encoding="utf-8",
        )
    else:
        atomic_write_json(path, params)


def prepare_task_spec(
    *,
    trial_number: int,
    params: dict[str, Any],
    source_config: SourceConfig,
    build_task: Callable[..., TaskSpec],
    experiment_root: Path,
    base_dir: Path | None,
) -> TaskSpec:
    """Create task dir/config and call the user's build_task.

    Layout:
      <experiment_root>/tasks/trial-XXXXXX/           experiment_dir
        .orchestrator/                                workdir/task_dir
          config.{json|yaml}
    """
    task_id = f"trial-{trial_number:06d}"
    experiment_dir = experiment_root / "tasks" / task_id
    try:
        experiment_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise RuntimeError(
            f"task experiment directory already exists: {experiment_dir}; refusing to reuse it"
        ) from exc
    task_dir = ensure_dir(experiment_dir / ".orchestrator")
    config_format = source_config.config_format.lower()
    config_path = task_dir / ("config.yaml" if config_format == "yaml" else "config.json")
    write_config(config_path, params, config_format)

    spec = build_task(
        trial_number=trial_number,
        params=params,
        task_id=task_id,
        workdir=task_dir,
        experiment_dir=experiment_dir,
        config_path=config_path,
    )
    if not isinstance(spec, TaskSpec):
        raise TypeError("build_task must return TaskSpec")
    if spec.trial_id is None:
        spec.trial_id = str(trial_number)
    if not spec.family or spec.family == "default":
        spec.family = source_config.family
    spec.workdir = task_dir
    if spec.experiment_dir is None:
        spec.experiment_dir = experiment_dir
    if spec.cwd is None:
        spec.cwd = base_dir
    if spec.result_path is None:
        spec.result_path = task_dir / "result.json"
    return spec
