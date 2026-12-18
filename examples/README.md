# 从 examples 接入

如果你只是使用这套编排器，**不需要读 `orchestrator/` 核心代码**。需要看的是：

- `examples/config.example.yaml`：Optuna/TPE 配置（字段、枚举、范围）
- `examples/config.grid.example.yaml`：网格 n 遍配置
- `examples/fake_search.py`：Optuna/TPE 适配模块模板（`suggest` + `build_task`）
- `examples/fake_grid.py`：网格适配模块模板（`grid` + `build_task`）
- `examples/fake_task.py`：Python 流水线/任务模板（读 config、写 result）
- `examples/pipeline_template.sh`：bash 流水线模板
- `docs/reference/integration_guide.md`：完整接入契约
- `docs/reference/INSTALL.md` / `docs/reference/TROUBLESHOOTING.md`：安装与故障
- 设计文档 `docs/reference/design*.md` 是维护者参考，不是接入必读

## 先选一种使用方式

| | Optuna/TPE | 网格 n 遍 |
|---|---|---|
| 适配函数 | `suggest(trial) -> dict` | `grid() -> list[dict]` |
| 配置入口 | `source.kind: optuna` | `source.kind: grid` |
| 示例 | `config.example.yaml` + `fake_search.py` | `config.grid.example.yaml` + `fake_grid.py` |
| 结束条件 | `target_trials` / `increment_trials`，或两者 null 的无上限模式 | `len(grid) × replicates` 全部覆盖后自动结束 |
| 调度 | 冷启动 K 后按预测准入 | 默认 ramp（先每卡最多 1 个）；`cold_start.enabled=true` 时可先 K 轮冷启动 |
| study trial | `suggest` 参数，TPE 采样 | 固定参数，不经过 TPE；失败/跳过也算覆盖 |

两种方式共用 `build_task` 和任务契约；也可以让同一个适配模块同时提供两个函数，示例拆成两个文件只是为了看清入口差异。

## 方式 A：Optuna/TPE

需要实现两个函数：

```python
def suggest(trial) -> dict:
    return {"lr": trial.suggest_float("lr", 1e-5, 1e-2, log=True)}

def build_task(*, trial_number, params, task_id,
               workdir, experiment_dir, config_path) -> TaskSpec:
    ...
```

配置示例：

```yaml
source:
  kind: optuna
  module: my_adapter
  suggest: suggest
  build_task: build_task

# 二选一；都留 null 表示无上限
increment_trials: 100
# target_trials: 500

# 并发调度时限制未完成 trial（queued + running）；null 回退 max_pending
max_pending: 2
max_outstanding: 8
```

`OptunaTaskSource` 默认使用 `TPESampler(constant_liar=True)`，让 RUNNING trial 以虚拟目标参与建模；并发 ask 时仍应设置 `max_outstanding`，否则未完成 trial 过多会导致重复采样。旧版 Optuna 不支持 `constant_liar` 时只记录 warning，此时该上限更重要。

启动：

```bash
python -m orchestrator.run --config my_optuna.yaml
```

完整示例：`examples/config.example.yaml` + `examples/fake_search.py`。

## 方式 B：网格 n 遍

有限组合、只要求覆盖时使用；不需要 TPE：

```python
def grid() -> list[dict]:
    return [
        {"lr": 0.001, "batch_size": 32},
        {"lr": 0.001, "batch_size": 64},
    ]

def build_task(...) -> TaskSpec: ...  # 与方式 A 相同
```

```yaml
source:
  kind: grid
  module: my_adapter
  grid: grid
  build_task: build_task
  replicates: 3

target_trials: null
increment_trials: null
```

启动：

```bash
python -m orchestrator.run --config my_grid.yaml
```

完整示例：`examples/config.grid.example.yaml` + `examples/fake_grid.py`。

网格语义：

- 每个 `(组合, replicate)` 是一条 study trial，参数固定、不经过 TPE；
- 每个组合尝试过就算覆盖；成功写目标值，失败/OOM 记 `FAIL`，空系统也放不下的记 `PRUNED`/`skipped_never_fits`，都算已覆盖；
- 结果仍写 study、`index.jsonl`、任务目录、资源面板；
- 默认 ramp：先每卡最多 1 个任务，不等首轮结束，之后按正常准入一卡多任务；
- `cold_start.enabled=true` 且 `per_device>0` 时优先 K 轮串行冷启动，结束后再预测装箱；冷启动期间仍跳过 `never_fits` 的格子；
- 续跑扫描 study 的 `phase=grid` + `replicate`/`grid_key`，终态单元格跳过，RUNNING 自动标 FAIL；
- 网格跑完 source 返回 None，自动结束；没有 TPE 阶段；
- `grid()` 必须返回非空 `list[dict]`，参数值必须是 scalar/hashable；条件参数用显式组合列表。

## 公共部分：`build_task` 与可执行流水线

两种方式的任务构造相同。需要提供：

1. **`build_task`**
   ```python
   def build_task(*, trial_number, params, task_id,
                  workdir, experiment_dir, config_path) -> TaskSpec: ...
   ```
2. **可执行流水线**（bash 或 python 命令）：
   - 读 `config_path`；
   - 业务产物写 `experiment_dir`（`ORCH_EXPERIMENT_DIR`）；
   - 结果写 `ORCH_RESULT_PATH`；
   - 用 Runner 给的设备 env，不要覆盖。

## 最小流程

```bash
pip install -r requirements.txt

# 方式 A：Optuna/TPE
cp examples/config.example.yaml my_optuna.yaml
# 改 base_dir / experiment_root / source.module / target_trials|increment_trials
python -m orchestrator.run --config my_optuna.yaml

# 方式 B：网格 n 遍
cp examples/config.grid.example.yaml my_grid.yaml
# 改 base_dir / experiment_root / source.module / source.replicates
python -m orchestrator.run --config my_grid.yaml
```

先用 `examples.fake_search` 或 `examples.fake_grid` 跑通，再把 `source.module` 换成你的模块。

## TaskSpec 关键字段

| 字段 | 含义 |
|---|---|
| `command` | argv；`bash`/`python` 都行 |
| `workdir` | task_dir：config/result/monitor/logs（`.orchestrator/`） |
| `experiment_dir` | 任务实验文件夹：bash 业务产物写这里 |
| `cwd` | 子进程工作目录；省略用 `base_dir`；相对按 `base_dir` |
| `result_path` | 默认 `workdir/result.json` |
| `env` | 额外环境变量 |
| `timeout_s` | 超时杀进程树 |
| `config` | 参数 dict，预测器用它做历史索引 |

## Runner 注入的环境变量

| 变量 | 含义 |
|---|---|
| `ORCH_TASK_ID` | task id（`trial-000123`） |
| `ORCH_TRIAL_ID` | Optuna trial number |
| `ORCH_EXPERIMENT_DIR` | 任务实验文件夹；业务产物写这里 |
| `ORCH_WORKDIR` | task_dir（`.orchestrator/`） |
| `ORCH_CWD` | 实际 Popen cwd |
| `ORCH_RESULT_PATH` | `result.json` 路径 |
| `ORCH_DEVICE_ID` | 分配的卡 id |
| `ORCH_SELF_REPORT_PATH` | 可选显存自报文件路径 |
| `CUDA_VISIBLE_DEVICES` / `ASCEND_RT_VISIBLE_DEVICES` | 设备可见性；只设置一次 |

## result.json

任务结束写一次：

```json
{"status": "ok", "objectives": [0.87], "error_type": null, "error_message": null}
```

失败时写 `status=failed`/`error_type`，退出码非 0；Runner 读不到文件也会判失败。

### 可选：自报显存峰值

如果同卡多任务并行，或任务自身有多个 GPU 进程，整卡 delta 无法可靠归因；任务可以在结束时写：

```json
{"peak_vram": 123456789}
```

到 `ORCH_SELF_REPORT_PATH`（即 `<workdir>/resource_monitor/self_report.json`，单位字节）。PID 探针未确认或当前任务没有匹配 PID 时 Runner 优先采信；不写也能运行，无法归因时显存记为 unknown/null，不会写成 0。

最简单的 PyTorch 写法：

```python
import json
import os
from pathlib import Path

import torch

if torch.cuda.is_available():
    peak_vram = int(torch.cuda.max_memory_allocated())  # bytes
    # 想更接近整卡占用可改用 torch.cuda.max_memory_reserved()
    report = Path(os.environ["ORCH_SELF_REPORT_PATH"])
    report.parent.mkdir(parents=True, exist_ok=True)
    tmp = report.with_name(report.name + ".tmp")
    tmp.write_text(json.dumps({"peak_vram": peak_vram}), encoding="utf-8")
    os.replace(tmp, report)
```

编排器在任务启动前会运行 `monitor.pid_probe` 的短 CUDA 探针；探针 PID 与 NVML PID 匹配后，任务显存优先按进程树 PID 求和。探针不可用或本任务没有匹配 PID 时，依次回退 self-report、单 GPU 进程的整卡 delta、unknown。探针的 `python` 必须能 import torch；不可用不会阻塞实验。

host 内存优先 PSS，PSS 不可用时回退 RSS；`summary.json` 的 `host_mem_bytes.source` / `host_known` 标明来源和是否真实测量。任务启动时按预测峰值加入 reservation，结束/失败/取消后释放；`host_mem.reserve` 与 `scheduler.vram_reserve_mib` 是固定外部 headroom，已启动任务不驱逐。

## 目标与 active-run

- `target_trials`：study 累计目标；`increment_trials`：本次增量；**最多一个非 null**；
- 两个都 null：无上限，`Ctrl+C` 一次或写 `<experiment_root>/orchestrator/stop` 强制停；写 `orchestrator/drain` 只停止生成，等队列/运行任务跑完；
- 同一 `experiment_root` 同时只允许一个 core；启动会检测 `active_run.json`；
- PID 活着但心跳过期默认拒绝，确认后加 `--force`；
- `max_pending` 限制队列深度；`max_outstanding` 限制 queued + running，`null` 回退 `max_pending`；TPE 并发 ask 时用它限制未完成 trial；
- SSH 断开后从任意终端停止：`python -m orchestrator.stop --config <CONFIG_PATH>` 或 `--root <EXPERIMENT_ROOT>`；先看列表加 `--dry-run`，保留面板加 `--keep-panels`；不要用 `pkill -f python`；
- 只想暂停生成和队列启动：`python -m orchestrator.pause --config <CONFIG_PATH>`；运行中继续，`--resume` 继续；不是任务级 checkpoint；
- 被停止打断的试次产物是残缺的；grid 的失败/取消会算已覆盖，重试需换新 study。

## 选卡策略

`scheduler.placement_policy` 只决定“放得下的卡里选哪张”：

- `least_loaded`（默认）：剩余显存最大（实测 used 与运行中预留取较大值）；
- `best_fit`：剩余最小但放得下；
- `first_fit`：device index 最小的可放卡；
- `round_robin`：轮转；
- `by_utilization`：GPU 利用率最低，无数据时回退 `least_loaded`。

`scheduler.vram_reserve_mib` 是每卡固定外部显存余量；host 外部余量用 `host_mem.reserve`。`scheduler.max_running` / `max_running_per_device` 可限制全局/每卡同时运行任务数，null = 不限。

只使用部分物理 GPU 时用 `device_indices: [0, 1, 2, 5]`（NVML 启动时解析 UUID/显存；与 `devices` 互斥，索引错误启动即报错）。

## 流水线设计约束

MUST（不满足会导致结果不可信/监控失效/互相污染）：

- 业务产物写 `ORCH_EXPERIMENT_DIR`；不要依赖 `cwd`，`cwd` 可能是流水线仓库而不是实验目录；
- `result.json` 写 `ORCH_RESULT_PATH`，成功退出码 0，失败非 0；
- 根进程等待所有子进程结束；不要 `nohup`/daemon/`setsid`，否则监控和清理会丢失；
- 不覆盖 `CUDA_VISIBLE_DEVICES` / `ASCEND_RT_VISIBLE_DEVICES`，用相对 `cuda:0` / `npu:0`；
- 不改原始 sh/源码：需要时把脚本复制到 `experiment_dir/.orchestrator/` 再运行，命令指向副本；`cwd` 仍保持你配置的启动路径；注意复制后 `$0`/`dirname "$0"` 会变；
- 不写 `state.json`、`index.jsonl`、Optuna SQLite、其他任务目录；只写自己的 `experiment_dir` 和 `.orchestrator/result.json`；
- 不要把输出写成相对 `cwd` 的固定路径；用 env 或绝对路径；
- 不要中途修改正在跑的脚本/配置；配置由适配器写好后只读。

SHOULD（影响可复现性/可运维性）：

- 用 `set -euo pipefail`；失败时也尽量写 `result.json` 的 `status=failed`/error；
- 临时文件放在 `experiment_dir` 下，结束时清理；
- 日志写 `experiment_dir` 或 stdout/stderr（Runner 会收 `.orchestrator/logs/`）；
- 不要依赖交互输入、固定端口、全局临时文件名；
- 需要记录什么由脚本内部决定；编排器不要求记录脚本版本/hash。

> 提示：共享数据集建议只读。这是使用习惯，不是编排器要求；本项目不引入文件锁。

当前系统强制的是：`result.json`/退出码、设备 env、任务目录唯一、active-run；**输出位置、脚本只读、不写共享路径主要靠调用者遵守**，没有文件系统沙箱。

### `cwd` 与 `$0` 的限制（内部机制）

Runner 启动任务时执行的是：

```text
subprocess.Popen(command, cwd = TaskSpec.cwd or base_dir)
```

- `cwd` 只决定**相对路径从哪里解析**（`./data`、`../config`）；
- `$0` 是 `command` 里的脚本路径（argv[0]），**不受 `cwd` 影响**；
- `$0` 不是可靠的“脚本真实路径”：
  - 绝对路径调用 → `$0` 是绝对路径；
  - 相对路径调用 → `$0` 相对 `cwd`；
  - `source script.sh` → `$0` 是调用它的 shell，不是被 source 的脚本；此时要用 `${BASH_SOURCE[0]}`；
  - 通过 PATH/符号链接调用时也可能不是真实文件位置。

因此，把脚本复制到 `experiment_dir/.orchestrator/` 并让 `command` 指向副本后：

- `cwd` 可以仍然是你配置的启动目录；
- 但 `$0` 已经变成副本路径；
- 如果脚本用 `dirname "$0"` / `${BASH_SOURCE[0]}` 去找**同级资源**（helper.sh、模板、python 文件），会从 `.orchestrator/` 找，找不到。

三种处理方式：

1. **原地运行原脚本**（最稳）：不复制，靠运行期间不改脚本保证一致性；`cwd` 保持配置。
2. **复制脚本 + 同级资源**到 `.orchestrator/`，或让脚本用 `PIPELINE_HOME`/绝对路径/`ORCH_EXPERIMENT_DIR` 定位资源。
3. 不要把 `cwd` 设成 `.orchestrator` 来“修复” `$0`：`cwd` 不会改变 argv[0]，只会改变相对路径基准。

原因：`$0` 是 shell 语义，不是编排器能控制的；Runner 只负责 `Popen(cwd=...)` 和注入环境变量，不会复制/改写脚本，也无法知道脚本依赖哪些同级资源。复制脚本只能解决“运行期间原脚本被修改”，不能解决 `$0` 路径变化；两者要分开处理。

诊断方法：在脚本开头加一行：

```bash
echo "cwd=$(pwd) argv0=$0 bash_source=${BASH_SOURCE[0]:-}"
```

## 不要做

- 不要覆盖 `CUDA_VISIBLE_DEVICES` / `ASCEND_RT_VISIBLE_DEVICES`；
- 不要把业务产物写到启动目录或 `workdir` 以外的随意位置；
- 不要让流水线 daemon/nohup 逃逸根进程；
- 不要手改 `state.json`、`index.jsonl`、Optuna SQLite；
- 不要在同一 study root 同时跑两个 dispatcher。
