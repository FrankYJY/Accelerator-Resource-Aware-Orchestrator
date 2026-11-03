"""Optuna/TPE adapter example.

Optuna mode needs ``suggest(trial) -> dict`` and ``build_task``.
For the finite-grid mode without TPE, see ``fake_grid.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from orchestrator.types import TaskSpec


def suggest(trial) -> dict:
    return {
        "sleep_s": trial.suggest_float("sleep_s", 0.5, 1.5),
        "mem_mb": trial.suggest_categorical("mem_mb", [16, 32, 64]),
        "score": trial.suggest_float("score", 0.0, 1.0),
        "fail": trial.suggest_categorical("fail", [False, False, False, True]),
    }


def build_task(*, trial_number, params, task_id, workdir, experiment_dir, config_path) -> TaskSpec:
    script = Path(__file__).resolve().parent / "fake_task.py"
    result_path = Path(workdir) / "result.json"
    return TaskSpec(
        task_id=task_id,
        trial_id=str(trial_number),
        family="fake",
        command=[
            sys.executable,
            str(script),
            "--config",
            str(config_path),
            "--experiment-dir",
            str(experiment_dir),
            "--result",
            str(result_path),
        ],
        workdir=Path(workdir),
        experiment_dir=Path(experiment_dir),
        # cwd=Path(__file__).resolve().parent.parent,  # 需要时指定执行目录；省略则用 base_dir
        config=dict(params),
        result_path=result_path,
        timeout_s=120.0,
    )

    # 旧写法（不使用 cwd，仅作参考）：用 shell 先 cd 再运行。
    # 注意：路径有空格时请用 shlex.quote；输出/result 仍用绝对路径。
    # command=[
    #     "bash", "-lc",
    #     f"cd {Path(__file__).resolve().parent.parent} && "
    #     f"{sys.executable} {script} --config {config_path} --result {result_path}",
    # ]
