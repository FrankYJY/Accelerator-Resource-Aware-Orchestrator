from __future__ import annotations

import importlib
import logging
import sys
from pathlib import Path
from typing import Any

from ..config import SourceConfig, StudyConfig
from ..types import TaskResult, TaskSpec, TaskStatus
from .task_factory import prepare_task_spec

logger = logging.getLogger(__name__)


class GridTaskSource:
    """Fixed grid × replicates, recorded as Optuna trials without a sampler.

    - grid() -> list[dict] defines the finite combinations.
    - replicates repeats the whole grid n times.
    - Every cell is marked with user_attrs phase=grid / grid_key / replicate.
    - Terminal trials (COMPLETE/FAIL/PRUNED) are considered covered; resume
      skips them.
    - No TPE: trials are added with fixed params.
    """

    finite = True
    ramp_one_per_device = True
    # Even during an optional cold-start phase, never start a cell that
    # cannot fit on an empty system; it is PRUNED and counted as covered.
    enforce_never_fits = True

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
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("optuna is required for the grid source; pip install optuna") from exc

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
        self.grid_fn = getattr(module, source_config.grid)
        self.build_task = getattr(module, source_config.build_task)

        self.study = optuna.create_study(
            study_name=study_config.name,
            storage=study_config.storage,
            direction=study_config.direction,
            load_if_exists=True,
        )
        self._enable_wal()

        combos = list(self.grid_fn() or [])
        if not combos:
            raise ValueError("grid() returned no combinations")
        self.replicates = max(1, int(source_config.replicates))
        self.cells: list[tuple[int, int, dict[str, Any]]] = []
        for replicate in range(self.replicates):
            for grid_key, params in enumerate(combos):
                if not isinstance(params, dict):
                    raise TypeError("each grid combination must be a dict")
                self.cells.append((replicate, grid_key, dict(params)))

        self.total_trials = len(self.cells)
        self._param_distributions = self._build_distributions()
        self._covered = self._load_covered()
        self._cursor = 0
        self._trials: dict[str, int] = {}
        self._coords: dict[str, tuple[int, int]] = {}

    def _build_distributions(self) -> dict[str, Any]:
        from optuna.distributions import CategoricalDistribution

        values_by_key: dict[str, list[Any]] = {}
        for _, _, params in self.cells:
            for key, value in params.items():
                try:
                    hash(value)
                except TypeError as exc:
                    raise TypeError(
                        f"grid parameter {key!r} must be a scalar/hashable value"
                    ) from exc
                bucket = values_by_key.setdefault(key, [])
                if value not in bucket:
                    bucket.append(value)
        return {
            key: CategoricalDistribution(values)
            for key, values in values_by_key.items()
        }

    # ------------------------------------------------------------------
    def _enable_wal(self) -> None:
        if not self.study_config.storage.startswith("sqlite:///"):
            return
        try:
            storage = getattr(self.study, "_storage", None)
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

    def _load_covered(self) -> set[tuple[int, int]]:
        covered: set[tuple[int, int]] = set()
        for trial in self.study.get_trials(deepcopy=False):
            if trial.user_attrs.get("phase") != "grid":
                continue
            try:
                replicate = int(trial.user_attrs["replicate"])
                grid_key = int(trial.user_attrs["grid_key"])
            except (KeyError, TypeError, ValueError):
                continue
            if trial.state in {
                self.optuna.trial.TrialState.COMPLETE,
                self.optuna.trial.TrialState.FAIL,
                self.optuna.trial.TrialState.PRUNED,
            }:
                covered.add((replicate, grid_key))
        return covered

    def _distributions(self, params: dict[str, Any]) -> dict[str, Any]:
        return {
            key: self._param_distributions[key]
            for key in params
            if key in self._param_distributions
        }

    # ------------------------------------------------------------------
    def ask(self) -> TaskSpec | None:
        while self._cursor < len(self.cells):
            replicate, grid_key, params = self.cells[self._cursor]
            self._cursor += 1
            if (replicate, grid_key) in self._covered:
                continue

            self.study.add_trial(
                self.optuna.trial.create_trial(
                    state=self.optuna.trial.TrialState.RUNNING,
                    params=params,
                    distributions=self._distributions(params),
                    user_attrs={
                        "phase": "grid",
                        "replicate": replicate,
                        "grid_key": grid_key,
                    },
                )
            )
            # optuna.Study.add_trial() returns None; the newest trial is the
            # one we just added.
            trial = self.study.trials[-1]
            try:
                spec = prepare_task_spec(
                    trial_number=trial.number,
                    params=params,
                    source_config=self.source_config,
                    build_task=self.build_task,
                    experiment_root=self.experiment_root,
                    base_dir=self.base_dir,
                )
            except Exception:
                self.study.tell(trial.number, state=self.optuna.trial.TrialState.FAIL)
                self._covered.add((replicate, grid_key))
                raise
            self._trials[spec.task_id] = trial.number
            self._coords[spec.task_id] = (replicate, grid_key)
            return spec
        return None

    def tell(self, result: TaskResult) -> None:
        trial_number = self._trials.pop(result.task_id, None)
        coords = self._coords.pop(result.task_id, None)
        if trial_number is None:
            logger.warning("tell() for unknown grid task %s", result.task_id)
            return
        if coords is not None:
            self._covered.add(coords)
        try:
            if result.status == TaskStatus.SUCCEEDED and result.objectives is not None:
                values: float | tuple[float, ...]
                if len(result.objectives) == 1:
                    values = float(result.objectives[0])
                else:
                    values = tuple(float(v) for v in result.objectives)
                self.study.tell(trial_number, values=values)
            elif result.status in {TaskStatus.SKIPPED_NEVER_FITS, TaskStatus.CANCELLED}:
                self.study.tell(trial_number, state=self.optuna.trial.TrialState.PRUNED)
            else:
                self.study.tell(trial_number, state=self.optuna.trial.TrialState.FAIL)
        except Exception:
            logger.exception("Failed to tell grid trial %s", trial_number)

    def update_state(self, task_id: str, state: str) -> None:
        return None

    def cumulative_baseline(self, count_mode: str) -> int:
        return 0

    def fail_running_trials(self) -> int:
        running = self.study.get_trials(
            states=[self.optuna.trial.TrialState.RUNNING], deepcopy=False
        )
        for trial in running:
            if trial.user_attrs.get("phase") == "grid":
                try:
                    coords = (
                        int(trial.user_attrs["replicate"]),
                        int(trial.user_attrs["grid_key"]),
                    )
                    self._covered.add(coords)
                except (KeyError, TypeError, ValueError):
                    pass
            self.study.tell(trial.number, state=self.optuna.trial.TrialState.FAIL)
        return len(running)

    def close(self) -> None:
        return None
