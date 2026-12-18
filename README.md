# Accelerator-Resource-Aware-Orchestrator

面向异构加速卡（NVIDIA / 昇腾）的资源感知编排器，支持进程树级资源监控与可插拔超参搜索（当前实现为 Optuna）。

Resource-aware scheduler for heterogeneous accelerators (NVIDIA/Ascend), with process-tree monitoring and pluggable HPO (currently Optuna).

## 当前实现

- 单机、单卡任务、一卡多任务；NVIDIA/CPU 可用，昇腾留接口。
- FIFO + 队首预留 + 任务级峰值 reservation；运行中的预约资源不会被后续任务挤占。支持全局 `max_running` 和每卡 `max_running_per_device` 并发上限。
- 冷启动 K=3/卡；冷启动任务保留 reservation 记账，但由内部 force 控制位强制进入测量阶段。
- Runner 子进程 + 单次设备可见性 env + 进程树清理 + host 内存看门狗。
- 每任务监控（`tasks/<task_id>/.orchestrator/`）与整机监控；主机内存优先 PSS/cgroup，VRAM 启动前 PID probe 命中后按 PID 精确归因；无法测量时标 unknown，不用 estimate 冒充实测。
- 预测历史区分 measured/unknown；OOM 只保留观测下界，不做 safety factor 棘轮。
- SQLite（WAL）存 Optuna。
- 目标支持 study 累计 `target_trials`、本次增量 `increment_trials`、或两者都 null 的无上限模式。
- 支持 Optuna/TPE 与 `source.kind=grid` 的有限网格 n 遍模式（固定参数 trial、ramp/可选冷启动、续跑覆盖检测）。
- Optuna TPE 使用 `constant_liar=True`，并用 `max_outstanding` 限制已 ask 未完成 trial 数，避免并发下纯类别空间重复采样。
- 同一 study root 有 active-run 心跳检测；续跑自动标旧 RUNNING 为 FAIL。
- 资源面板（可选）+ Optuna Dashboard（可选）+ 一键启动器；资源面板含累计完成与 1h 滚动吞吐量（trials/hour）曲线，支持缩放/平移/框选。
- 停止支持 `orchestrator/stop`（取消）和 `orchestrator/drain`（停止生成、等队列/运行任务跑完）；SSH 断开后可用 `python -m orchestrator.stop --config/--root` 从任意终端停止。
- 支持 `orchestrator/pause` 文件或 `python -m orchestrator.pause` 暂停生成/启动，运行中任务继续；`--resume` 恢复。

## 文档

| 文档 | 用途 |
|---|---|
| [docs/INDEX.md](docs/INDEX.md) | 文档地图、读者、状态、更新触发 |
| [docs/reference/INSTALL.md](docs/reference/INSTALL.md) | 安装、配置、验证、移动、卸载 |
| [docs/reference/HUMAN_USAGE.md](docs/reference/HUMAN_USAGE.md) | 启动、观察、停止、恢复 |
| [docs/reference/integration_guide.md](docs/reference/integration_guide.md) | 外部任务/流水线接入 |
| [examples/README.md](examples/README.md) | 最小接入模板与清单（含 Python/bash 流水线模板） |
| [docs/reference/TROUBLESHOOTING.md](docs/reference/TROUBLESHOOTING.md) | 故障诊断与恢复 |
| [docs/reference/design.md](docs/reference/design.md) / [design_detailed.md](docs/reference/design_detailed.md) | 设计决策与详细理由 |
| [docs/reference/VERIFICATION.md](docs/reference/VERIFICATION.md) | 已验证命令、结果、未验证项 |
| [docs/reference/LLM_PROMPT.md](docs/reference/LLM_PROMPT.md) | Agent 操作边界与停止条件 |
| [docs/HANDOVER.md](docs/HANDOVER.md) | 接手 Agent 的当前交接说明 |
| [docs/reference/demand.md](docs/reference/demand.md) | 需求与边界 |
| [docs/playbook/README.md](docs/playbook/README.md) | 通用批量实验方法论/使用场景（对外分享版，非本仓库契约） |
| [docs/playbook/REPO_MAPPING.md](docs/playbook/REPO_MAPPING.md) | Playbook 与本仓库实际实现的对照（内部） |

## 快速开始

```bash
pip install -r requirements.txt

# 只跑核心（Optuna/TPE）
python -m orchestrator.run --config examples/config.example.yaml

# 网格 n 遍
python -m orchestrator.run --config examples/config.grid.example.yaml

# 核心 + 资源面板 + HPO 面板（一键）
python -m orchestrator.launch --config examples/config.example.yaml

# 只起面板
python -m orchestrator.launch --only-panels --config examples/config.example.yaml
```

示例端口在配置里：资源面板 8010、HPO 面板 8011；绑 `0.0.0.0`，研发局域网直接访问，无鉴权。

首次成功检查：

```bash
python -m pytest -q          # 期望 120 passed（Windows 另有 2 个 POSIX-only skip）
python -m orchestrator.run --config examples/config.example.yaml
# 检查 runs/demo/orchestrator/state.json：mode 最终为 done
```

## 停止一个正在运行的实验

SSH 断开后不需要找回原终端，也不要用 `ps` / `pkill -f python` 猜进程。用配置路径或实验根目录作为稳定锚点：

```bash
# 只查看将停止的进程，不杀
python -m orchestrator.stop --config <CONFIG_PATH> --dry-run
python -m orchestrator.stop --root <EXPERIMENT_ROOT> --dry-run

# 真正停止：先 SIGTERM 核心（等价 Ctrl+C），核心退出后兜底清理试次
python -m orchestrator.stop --config <CONFIG_PATH>
python -m orchestrator.stop --root <EXPERIMENT_ROOT>

# 只停核心和试次，保留 8010/8011 面板
python -m orchestrator.stop --config <CONFIG_PATH> --keep-panels
```

- `--config` 与 `--root` 二选一；同时给时 `--root` 优先。
- 默认交互确认；脚本或非交互场景加 `--yes`。
- `--wait 30` 是核心优雅退出等待时间，超时后 SIGKILL；`--via-file` 改用 `<EXPERIMENT_ROOT>/orchestrator/stop` 文件触发（信号被屏蔽或 Windows 需要优雅退出时）。
- 停止顺序是**核心优先**：先让核心停止生成并取消运行中任务，避免先杀试次后被调度器重拉；核心退出后仍存活的试次再按 `state.json` 的 `pid`/`pgid` 兜底清理。
- 试次归属用**进程组**（Runner 每个试次 `start_new_session=True`），不用命令行字符串匹配；marker/state 同时记录 PID 启动时间，PID 复用会拒绝 kill。
- 退出码：0 干净或已停止，1 参数/确认错误，2 仍有残留或不安全 marker。

## 暂停与继续

暂停“生成新 trial、启动排队任务”，不杀已经在跑的任务：

```bash
# 暂停
python -m orchestrator.pause --config <CONFIG_PATH>
python -m orchestrator.pause --root <EXPERIMENT_ROOT>

# 看状态（不改变）
python -m orchestrator.pause --config <CONFIG_PATH> --status

# 继续
python -m orchestrator.pause --config <CONFIG_PATH> --resume
```

也可以直接创建/删除文件：

```bash
touch <EXPERIMENT_ROOT>/orchestrator/pause
rm <EXPERIMENT_ROOT>/orchestrator/pause
```

`python -m orchestrator.launch` 启动成功后会同时打印 stop 和 pause/status/resume 命令提示。

- 暂停期间：不再 ask 新 trial，队列保留但不启动；运行中任务继续跑完并照常监控。
- 恢复后：继续生成新 trial，并启动队列中未开始的任务；不会重跑已完成任务。
- `state.json` 会显示 `mode=paused`、`paused=true`、`stop_asking=false`。
- pause 文件不会在 core 启动时自动删除；重启后仍处于暂停，需要显式 `--resume`/删除文件。
- 优先级 `stop > drain > pause`：有 drain 时允许队列/运行中任务跑完，pause 不再阻止启动；有 stop 时直接取消。
- 暂停期间不推进目标收尾；需要恢复或 stop 才会结束。
- 暂停不是冻结，也不是任务级 checkpoint；重启 core 后未完成任务不会恢复。

## 只使用部分卡

`devices: null` 时自动使用所有检测到的卡。只使用部分物理 GPU 时，用 `device_indices`（推荐，启动时通过 NVML 解析 UUID 和总显存）：

```yaml
device_indices: [0, 1, 2, 5]
```

- 与 `devices` 互斥；不能空列表或重复索引；需要 `monitor.enable_gpu=true` 且 NVML 可用，否则启动直接报错。
- 只对列出的卡做准入、放置、`max_running_per_device` 和 reservation。
- `device_id` 会解析成 GPU UUID，Runner 写入 `CUDA_VISIBLE_DEVICES`；任务内部只看到一张卡，编号是 `cuda:0`。
- 手写 `devices` 列表仍可用，适合需要自定义 `device_id`/容量/名称的场景；两者不要同时配置。
- 索引写错或 NVML 不可用会在启动时报错，不会静默回退到全部卡。

## 选卡策略

`scheduler.placement_policy` 只影响“已经放得下的卡里选哪张”，不改变准入余量：

| 值 | 行为 |
|---|---|
| `least_loaded`（默认） | 剩余显存最大（实测 used 与运行中预留取较大值），优先摊开 |
| `best_fit` | 剩余最小但放得下，紧打包 |
| `first_fit` | device index 最小的可放卡 |
| `round_robin` | 设备轮转 |
| `by_utilization` | GPU 利用率最低；无数据时回退 `least_loaded` |

启动前编排器会运行 2~3 个短生命周期 CUDA 探针，检查探针 PID 是否出现在 NVML process list。匹配后任务显存优先按进程树 PID 求和；否则回退到 self_report、整卡 used 增量和 unknown。探针配置在 `monitor.pid_probe`，探针环境不可用不会阻塞实验。

升级旧配置时注意：默认选卡已从 `best_fit` 改为 `least_loaded`；需要旧行为时显式配置 `scheduler.placement_policy: best_fit`。

## 资源预约

任务启动时按预测峰值加入 reservation，整个任务生命周期持有，成功/失败/超时/OOM/取消/启动失败后统一释放；当前实际用量只作为安全下限，不会因任务当前还没用满而释放预约。外部 host/GPU 占用通过 `host_mem.reserve` 和 `scheduler.vram_reserve_mib` 留固定余量；已经启动的任务不驱逐、不为新外部任务让路。冷启动仍是独立测量阶段， reservation 照常记账，由内部 force 控制位允许超过计划容量启动。

并发上限：

```yaml
scheduler:
  max_running: 4                 # 全局同时在跑的任务数；null = 不限
  max_running_per_device: 2      # 每张卡同时在跑的任务数；null = 不限
```

两个上限对冷启动、ramp 和正常调度都生效；超限时只等待，不驱逐已运行任务。

另外：

- `max_pending` 是队列深度（已 ask、尚未进入 running 的任务）；
- `max_outstanding` 是 queued + running 的总数上限，`null` 时回退为 `max_pending`；它同时限制在飞任务总数，例如 `max_pending: 2` + `max_outstanding: null` 时即使 `max_running` 更大也只会跑 2 个任务；
- TPE 并发 ask 时显式设置 `max_outstanding`，否则未完成 trial 会过多，纯类别空间容易重复采样。

## 接入自己的搜索空间

先二选一：

| 使用方式 | 适配函数 | 配置示例 | 结束条件 |
|---|---|---|---|
| Optuna/TPE | `suggest(trial) -> dict` | `examples/config.example.yaml` + `examples/fake_search.py` | `target_trials` / `increment_trials`，或两者 null 的无上限模式 |
| 网格 n 遍 | `grid() -> list[dict]` | `examples/config.grid.example.yaml` + `examples/fake_grid.py` | `len(grid) × replicates` 覆盖完自动结束 |

两种方式都需要 `build_task`，任务契约相同；适配模块可以同时提供两个函数，用 `source.kind` 选择入口。

本仓库是独立依赖：不需要复制或修改本仓库源码；业务仓只提供适配模块、配置和流水线，两个代码仓独立版本管理，运行产物放在 `<EXPERIMENT_ROOT>`。仓库放置与连接方式见 [docs/reference/integration_guide.md](docs/reference/integration_guide.md) §3.1。

### Optuna/TPE

配置里的 `source.module` 指向一个 Python 模块，提供：

```python
def suggest(trial) -> dict:
    return {"lr": trial.suggest_float("lr", 1e-5, 1e-2, log=True)}

def build_task(*, trial_number, params, task_id, workdir, experiment_dir, config_path):
    # workdir       = task_dir：config/result/monitor/logs（编排器元数据）
    # experiment_dir= 任务实验文件夹：bash 只写这里
    result_path = Path(workdir) / "result.json"
    return TaskSpec(
        task_id=task_id,
        trial_id=str(trial_number),
        family="my-pipeline",
        command=[
            "bash", "/abs/path/pipeline.sh",
            "--config", str(config_path),
            "--experiment-dir", str(experiment_dir),
            "--result", str(result_path),
        ],
        workdir=workdir,
        experiment_dir=experiment_dir,
        cwd="/abs/path/to/repo",  # 子进程工作目录；省略则用 base_dir
        config=params,
        result_path=result_path,
    )

    # 旧写法（不使用 cwd，仅作参考）：把 cd 和脚本拼成一条 shell 命令。
    # 注意：路径有空格时请用 shlex.quote；输出/result 仍用绝对路径。
    # result_path = Path(workdir) / "result.json"
    # return TaskSpec(
    #     task_id=task_id,
    #     trial_id=str(trial_number),
    #     family="my-pipeline",
    #     command=[
    #         "bash", "-lc",
    #         f"cd /abs/path/to/repo && bash /abs/path/pipeline.sh "
    #         f"--config {config_path} --result {result_path}",
    #     ],
    #     workdir=workdir,
    #     experiment_dir=experiment_dir,
    #     config=params,
    #     result_path=result_path,
    # )
```

- 适配器在调用 `build_task` 前写 `config.{json|yaml}`（`source.config_format`，默认 json）。
- `source.module` 是点号模块名，不是文件路径。单文件 `orch_adapter.py` → `module: orch_adapter` + `sys_path: ["/path/to/dir"]`；包 `pkg/adapter.py` → `module: pkg.adapter` + `sys_path: ["/path/to/parent"]`。`sys_path` 的相对路径按配置文件目录解析；只有核心进程 import 它，任务子进程不 import。
- 设备由 Runner 通过 `CUDA_VISIBLE_DEVICES` / `ASCEND_RT_VISIBLE_DEVICES` 设置一次；命令里不要再传物理卡号。
- `workdir` 是 task 元数据目录（config/result/monitor/logs）；`experiment_dir` 是任务实验文件夹（bash 产物）。`cwd` 是 `Popen` 的工作目录，省略时用 `base_dir`；相对 `cwd` 按 `base_dir` 解析。
- 任务写 `result.json`：`{"status":"ok","objectives":[score]}`；详细契约见 `docs/reference/design_detailed.md`。

### 网格 n 遍

有限组合、只需要覆盖时，不经过 TPE：

```python
def grid() -> list[dict]:
    return [{"lr": 0.001, "batch_size": 32}, {"lr": 0.001, "batch_size": 64}]
```

```yaml
source:
  kind: grid
  module: examples.fake_grid
  grid: grid
  build_task: build_task
  replicates: 3
target_trials: null
increment_trials: null
```

`build_task` 与 Optuna 模式相同。每个 `(组合, replicate)` 是一条固定参数 study trial；失败/跳过/空系统放不下也算已覆盖；默认 ramp（先每卡最多 1 个，不等首轮结束），设置 `cold_start.enabled=true` 时先走 K 轮冷启动再预测装箱；网格跑完自动结束，没有 TPE 阶段。完整示例见 `examples/config.grid.example.yaml`。

## 目录

```
orchestrator/
  scheduler/      # 队列、准入、队首预留、dispatcher
  runner/         # 子进程、进程树、超时、结果
  monitor/        # TaskMonitor / SystemMonitor / NVML
  predictor/      # 历史分位数预测
  sources/        # Optuna ask/tell 适配器
  dashboard/      # 可选只读面板（资源面板自定义）
  run.py          # 核心入口
  launch.py       # 一键启动器
examples/         # fake search space + fake task + 配置
tests/            # 单元/集成测试
docs/             # reference/ 权威文档 + playbook/ 方法论 + INDEX/HANDOVER
```

根目录的 `worker.py`、`init_study.py`、`launch_workers.sh`、`optuna_objective.py` 是早期 Optuna 原型，保留作参考，新实现不依赖它们。
