# worker.py
from typing import Union

import optuna
import sys
import os
from optuna_objective import objective
from optuna.storages import RDBStorage
import argparse


def main(total_trials: Union[int, None], worker_id: str, gpu_id: Union[int, None]):
    # 连接到共享数据库
    storage_url = "sqlite:///optuna_study.db"
    study_name = "my_hpo_study"

    # 使用 RDBStorage 并配置连接参数
    storage = RDBStorage(
        url=storage_url,
        engine_kwargs={
            "connect_args": {
                "timeout": 60,  # 等待锁的超时时间（秒）
                "check_same_thread": False,
            }
        }
    )

    # 加载已有的 study
    study = optuna.load_study(
        study_name=study_name,
        storage=storage  # storage_url
    )

    # 自定义控制实验停止条件
    def stop_cb(study, trial):
        if total_trials is not None and total_trials > 0:
            n_done = len(study.get_trials(
                states=[optuna.trial.TrialState.COMPLETE]))
            if n_done >= total_trials:
                study.stop()

    # 持续优化（n_trials=None 表示一直跑直到达到 total_trials）
    # 使用 lambda 包装，传入 gpu_id
    study.optimize(
        lambda trial: objective(trial, gpu_id),
        n_trials=None,  # 不限制, 多进程使用本参数会有问题, 改为自定义控制
        callbacks=[stop_cb],  # 每个 trial 的 objective 执行完毕、状态被记录后，自动触发的钩子函数机制
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--total_trials", type=int, default=None)
    parser.add_argument("--worker_id", type=str, default="-1")
    parser.add_argument("--gpu_id", type=str, default=None, help="预留接口")
    args = parser.parse_args()
    main(args.total_trials, args.worker_id, args.gpu_id)
