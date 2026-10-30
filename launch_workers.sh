#!/bin/bash
# launch_workers.sh

NUM_GPUS=7  # total available gpus
WORKERS_PER_GPU=4  # upper limit
TOTAL_TRIALS=500  # 总共要跑的试验数

# 可选：先初始化数据库(代码内配置为不清空已有数据库会断点续跑)
python init_study.py

# 数组,收集所有pids便于跟踪和手动中断
pids=()

# 为每张卡启动多个 Worker
for gpu in $(seq 0 $((NUM_GPUS-1)))
do
    for worker_id in $(seq 1 $WORKERS_PER_GPU)
    do
        echo "Starting worker on GPU $gpu (worker $worker_id)"
        # 每个 Worker 独立运行，通过环境变量 CUDA_VISIBLE_DEVICES 绑定到指定 GPU
        # 不传total-trials,argparse 里 default=None,意味着无上限
        CUDA_VISIBLE_DEVICES=$gpu \
            python worker.py \
                --total_trials $TOTAL_TRIALS \
                --gpu_id $gpu \
                --worker_id "$gpu-$worker_id" &

        pids+=($!)
        # 可选：添加短暂延迟，避免所有 Worker 同时连接数据库
        sleep 0.5
    done
done

echo "All workers launched (${#pids[@]} processes). Waiting..."
wait
echo "All workers finished."
