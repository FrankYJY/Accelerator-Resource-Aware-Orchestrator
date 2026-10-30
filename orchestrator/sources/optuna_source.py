from __future__ import annotations

import importlib
import logging
import sys
from pathlib import Path
from typing import Any

from ..config import SourceConfig, StudyConfig
from ..types import TaskResult, TaskSpec, TaskStatus
from ..utils import atomic_write_json, ensure_dir

logger = logging.getLogger(__name__)


class OptunaTaskSource:
    """Optuna adapter using study.ask()/study.tell().

    One study = one search space = one pipeline family. The adapter imports a
    user module with:

        suggest(trial) -> dict
        build_task(*, trial_number, params, task_id, workdir, config_path) -> TaskSpec

    It writes params to <workdir>/config.json before calling build_task.
    """

    def __init__(
        self,
        *,
        study_config: StudyConfig,
        source_config: SourceConfig,
        experiment_root: str | Path,
        base_dir: str | Path | None = None,
    ) -> None:
        try:
            import optuna
        except ImportError as exc:  # pragma: no cover - dependency check
            raise RuntimeError("optuna is required for the Optuna source; pip install optuna") from exc

        self.optuna = optuna
        self.study_config = study_config
        self.source_config = source_config
        self.experiment_root = Path(experiment_root)
        self.base_dir = Path(base_dir) if base_dir is not None else self.experiment_root

        for entry in source_config.sys_path:
            path = Path(entry)
            if not path.is_dir():
                raise RuntimeError(f"source.sys_path entry is not a directory: {path}")
            if str(path) not in sys.path:
                sys.path.insert(0, str(path))

        module = importlib.import_module(source_config.module)
        self.suggest = getattr(module, source_config.suggest)
        self.build_task = getattr(module, source_config.build_task)

        kwargs: dict[str, Any] = {
            "study_name": study_config.name,
            "storage": study_config.storage,
            "direction": study_config.direction,
            "load_if_exists": True,
        }
        if study_config.sampler_startup_trials is not None:
            kwargs["sampler"] = optuna.samplers.TPESampler(
                n_startup_trials=int(study_config.sampler_startup_trials)
            )
        self.study = optuna.create_study(**kwargs)
        self._enable_wal()
        self._trials: dict[str, Any] = {}

    @staticmethod
    def _write_config(path: Path, params: dict[str, Any], config_format: str) -> None:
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

    def _enable_wal(self) -> None:
        if not self.study_config.storage.startswith("sqlite:///"):
            return
        try:
            storage = getattr(self.study, "_storage", None)
            # Optuna wraps RDBStorage in _CachedStorage; unwrap it.
            backend = getattr(storage, "_backend", storage)
            engine = getattr(backend, "engine", None)
            if engine is None:
                return
            with engine.connect() as conn:
                conn.exec_driver_sql("PRAGMA journal_mode=WAL")
                conn.exec_driver_sql("PRAGMA busy_timeout=60000")
            try:
                from sqlalchemy import event

                @event.listens_for(engine, "connect")
                def _set_sqlite_pragmas(dbapi_connection, connection_record):  # noqa: ARG001
                    cursor = dbapi_connection.cursor()
                    try:
                        cursor.execute("PRAGMA journal_mode=WAL")
                        cursor.execute("PRAGMA busy_timeout=60000")
                    finally:
                        cursor.close()
            except Exception:
                pass
        except Exception as exc:
            logger.debug("Could not enable SQLite WAL: %s", exc)

    # ------------------------------------------------------------------
    def ask(self) -> TaskSpec | None:
        trial = self.study.ask()
        task_id = f"trial-{trial.number:06d}"
        experiment_dir = self.experiment_root / "tasks" / task_id
        try:
            experiment_dir.mkdir(parents=True, exist_ok=False)
        except FileExistsError as exc:
            self.study.tell(trial, state=self.optuna.trial.TrialState.FAIL)
            raise RuntimeError(
                f"task experiment directory already exists: {experiment_dir}; "
                "refusing to reuse it"
            ) from exc
        task_dir = ensure_dir(experiment_dir / ".orchestrator")
        config_format = self.source_config.config_format.lower()
        config_path = task_dir / ("config.yaml" if config_format == "yaml" else "config.json")
        try:
            params = dict(self.suggest(trial) or {})
            self._write_config(config_path, params, config_format)
            spec = self.build_task(
                trial_number=trial.number,
                params=params,
                task_id=task_id,
                workdir=task_dir,
                experiment_dir=experiment_dir,
                config_path=config_path,
            )
            if not isinstance(spec, TaskSpec):
                raise TypeError("build_task must return TaskSpec")
            if spec.trial_id is None:
                spec.trial_id = str(trial.number)
            if not spec.family or spec.family == "default":
                spec.family = self.source_config.family
            # The orchestrator owns the task metadata dir; keep monitor/result
            # inside it. The task's own outputs go to experiment_dir.
            spec.workdir = task_dir
            if spec.experiment_dir is None:
                spec.experiment_dir = experiment_dir
            if spec.cwd is None:
                spec.cwd = self.base_dir
            if spec.result_path is None:
                spec.result_path = task_dir / "result.json"
            trial.set_user_attr("task_id", task_id)
            trial.set_user_attr("queue_state", "asked")
            self._trials[spec.task_id] = trial
            return spec
        except Exception as exc:
            logger.exception("Could not build task for trial %s", trial.number)
            trial.set_user_attr("error", str(exc))
            self.study.tell(trial, state=self.optuna.trial.TrialState.FAIL)
            raise

    def tell(self, result: TaskResult) -> None:
        trial = self._trials.pop(result.task_id, None)
        if trial is None:
            logger.warning("tell() for unknown task %s", result.task_id)
            return
        try:
            trial.set_user_attr("queue_state", result.status.value)
            trial.set_user_attr("error_type", result.error_type)
        except Exception:
            pass
        try:
            if result.status == TaskStatus.SUCCEEDED and result.objectives is not None:
                values: float | tuple[float, ...]
                if len(result.objectives) == 1:
                    values = float(result.objectives[0])
                else:
                    values = tuple(float(v) for v in result.objectives)
                self.study.tell(trial, values=values)
            elif result.status in {
                TaskStatus.SKIPPED_NEVER_FITS,
                TaskStatus.CANCELLED,
            }:
                self.study.tell(trial, state=self.optuna.trial.TrialState.PRUNED)
            else:
                self.study.tell(trial, state=self.optuna.trial.TrialState.FAIL)
        except Exception:
            logger.exception("Failed to tell Optuna about task %s", result.task_id)

    def update_state(self, task_id: str, state: str) -> None:
        trial = self._trials.get(task_id)
        if trial is None:
            return
        try:
            trial.set_user_attr("queue_state", state)
        except Exception:
            pass

    def cumulative_baseline(self, count_mode: str) -> int:
        """Completed/asked trials already in the study (for target_trials)."""
        trials = self.study.get_trials(deepcopy=False)
        if count_mode == "asked":
            return len(trials)
        return sum(1 for t in trials if t.state == self.optuna.trial.TrialState.COMPLETE)

    def fail_running_trials(self) -> int:
        """Mark stale RUNNING trials FAIL. Call only after acquiring the lease."""
        running = self.study.get_trials(
            states=[self.optuna.trial.TrialState.RUNNING], deepcopy=False
        )
        for trial in running:
            # get_trials() returns FrozenTrial; tell() accepts a Trial or an int
            # trial number.
            self.study.tell(trial.number, state=self.optuna.trial.TrialState.FAIL)
        return len(running)

    def close(self) -> None:
        return None
