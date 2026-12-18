# 第三方接入指南

> 读者：外部任务/流水线接入者 ｜ 状态：当前 ｜ Owner: 项目维护者 ｜ 更新触发：TaskSpec/配置/结果契约变化
> 面向“任务实现和流水线与我们不同”的使用者。
> 目标：说清楚需要了解什么、要提供什么、怎么放置和调用，以及当前这套系统对调用者的限制。
> 相关：[INSTALL.md](./INSTALL.md)、[TROUBLESHOOTING.md](./TROUBLESHOOTING.md)、[VERIFICATION.md](./VERIFICATION.md)。
> 最小示例：[examples/README.md](../../examples/README.md)、[examples/fake_search.py](../../examples/fake_search.py)（Optuna/TPE）、[examples/fake_grid.py](../../examples/fake_grid.py)（网格）、[examples/fake_task.py](../../examples/fake_task.py)。

## 1. 这套系统负责什么、不负责什么

负责：

- 用 Optuna 生成 trial（`suggest`）；
- 把 trial 变成一个可执行任务（`build_task`）；
- FIFO 排队、准入、放置到单张卡；
- 以子进程运行任务，设置一次设备可见性；
- 采集进程树 / 整机资源；
- 根据历史预测资源、决定是否放得下；
- 把任务的 objective/status 写回 Optuna；
- 可选资源面板 / Optuna Dashboard。

不负责：

- 你的模型、数据、训练代码、sh 流水线内部逻辑；
- 安装你的 Python/conda 环境；
- 多机、多卡任务、环节级拆分、抢占；
- 每个任务独立的 cgroup / Job Object 硬隔离；
- 复杂的认证 / 反向代理；
- 自动重试失败任务；
- Dispatcher 重启后的队列恢复（当前是内存队列）。

## 2. 调用者必须提供什么

### 2.1 一个可 import 的适配模块

在编排器配置里：

```yaml
source:
  module: your_project.orch_adapter   # 点号模块名，不是文件路径
  suggest: suggest
  build_task: build_task
  family: your-pipeline
  config_format: yaml                 # 你的流水线读 yaml 就改成 yaml
  # 可选：把适配模块的父目录加入核心进程 sys.path。
  # 绝对路径，或相对本配置文件；module 仍写点号模块名。
  sys_path:
    - ../your_project
```

`source.module` 本身不支持绝对路径/相对文件路径；它是 `importlib.import_module()` 的模块名。要让它可 import，三选一：

- `source.sys_path` 加目录（推荐，配置里就能表达）；
- `PYTHONPATH` 包含目录；
- `pip install -e /path/to/your_project` 或私有包安装。

`source.sys_path` 的相对路径按**配置文件所在目录**解析；`PYTHONPATH` 的相对路径按**进程 cwd** 解析。

常用映射：

| 适配文件 | `source.module` | `source.sys_path` |
|---|---|---|
| `/data/proj/orch_adapter.py` | `orch_adapter` | `["/data/proj"]` |
| `/data/proj/my_pkg/adapter.py` | `my_pkg.adapter` | `["/data/proj"]` |
| 仓库内 `examples/fake_search.py`（Optuna） | `examples.fake_search` | `[]`（仓库根在 sys.path） |
| 仓库内 `examples/fake_grid.py`（网格） | `examples.fake_grid` | `[]`（仓库根在 sys.path） |

只有**核心进程**会 import 这个模块，任务子进程不会。`orchestrator.launch` 的 cwd 是仓库根目录，所以外部适配模块优先用 `source.sys_path`，不要依赖相对 `PYTHONPATH`。

按 `source.kind` 提供对应入口；两种入口可以放在同一个模块里：

| `source.kind` | 搜索入口 | 任务构造 | 不使用的函数 |
|---|---|---|---|
| `optuna`（默认） | `suggest(trial) -> dict` | `build_task(...)` | `grid` |
| `grid` | `grid() -> list[dict]` | `build_task(...)` | `suggest` |

```python
def suggest(trial) -> dict:
    # Optuna/TPE：你的搜索空间；返回的 dict 就是 trial 参数
    ...

def grid() -> list[dict]:
    # 网格：有限组合列表；每个 dict 是一个组合
    ...

def build_task(*, trial_number, params, task_id, workdir, experiment_dir, config_path):
    # 两种模式共用
    # workdir        = task_dir：config/result/monitor/logs
    # experiment_dir = 任务实验文件夹：bash 只写这里
    # 返回 TaskSpec；这里只构造"怎么跑"，不跑任务
    ...
```

完整适配器示例：`examples/fake_search.py`（只看 `suggest`）与 `examples/fake_grid.py`（只看 `grid`）；两者复用同一个 `build_task`。

### 2.2 `TaskSpec` 的字段

| 字段 | 谁消费 | 说明 |
|---|---|---|
| `command: list[str]` | Runner | 直接 argv，`bash`/`python` 都行，不包 wrapper |
| `workdir: Path` | Runner/Monitor | task_dir：config/result/monitor/logs 的目录 |
| `experiment_dir: Path` | 任务 | 任务实验文件夹；bash 只写这里 |
| `cwd: Path \| None` | Runner | 子进程实际运行目录；省略时用 `base_dir`；相对值按 `base_dir` 解析 |
| `env: dict[str,str]` | Runner | 额外环境变量 |
| `result_path: Path` | Runner | 任务写结果的路径；默认 `<workdir>/result.json` |
| `timeout_s: float \| None` | Runner | 超时杀进程树 |
| `config: dict` | Predictor | 参数 dict，用于历史索引/预测；建议稳定 key |
| `family: str` | Predictor/Monitor | 流水线族标签；当前单族 |
| `trial_id: str` | 元数据 | 由适配器补 |

### 2.3 一条可执行的任务命令

任务命令需要满足：

1. 读取 `config_path`（JSON/YAML，由适配器写）；
2. 所有业务产物写到 `experiment_dir`（`ORCH_EXPERIMENT_DIR`）；
   控制文件 `result.json` 写到 `workdir`（即 `.orchestrator/`，`ORCH_RESULT_PATH`）；
3. 使用 Runner 给的单卡环境变量：
   - NVIDIA：`CUDA_VISIBLE_DEVICES=<uuid>`，任务内用 `cuda:0`；
   - 昇腾：`ASCEND_RT_VISIBLE_DEVICES=<index>`，任务内用 `npu:0`；
   - 不要覆盖它，也不要用物理卡号 `set_device`。
4. 结束时写 `result.json` 到 `ORCH_RESULT_PATH`（或 `result_path`）；
5. 正常成功退出码 0；失败非 0；
6. 如果脚本必须先 cd 到某个目录：用 `TaskSpec.cwd`，不要在命令里硬拼 `cd`（旧写法保留作参考）；
7. 可选：如果同卡多任务并行或 NVML 无法按进程归因，任务可写 `<workdir>/resource_monitor/self_report.json`，内容为 `{"peak_vram": <bytes>}`；不写也能运行，Runner 会依次尝试 PID 归因、整卡 delta，最后标 unknown。

### 2.4 任务/实验目录布局

```text
<experiment_root>/                  # study 根
  optuna.db
  state.json / system.jsonl / index.jsonl / decisions.jsonl
  logs/
  tasks/
    trial-000123/                   # experiment_dir：bash 产物
      .orchestrator/                # task_dir：config/result/monitor/logs
        result.json
        resource_monitor/
          summary.json
          self_report.json          # 可选，任务自报 VRAM 峰值
```

- `base_dir: null` → 配置文件目录；相对 `experiment_root` / `sys_path` / task `cwd` 都以它为准；
- `tasks` 不是 `experiment_root`，它是 study 根下的任务文件夹集合；
- 同一 study root 同时只跑一个 dispatcher（有 active-run 检测）。

结果文件：

```json
{"status": "ok", "objectives": [0.87], "error_type": null, "error_message": null}
```

失败时：

```json
{"status": "failed", "error_type": "your_error", "error_message": "..."}
```

可选的显存自报文件（推荐同卡多任务或任务自身多 GPU 进程时使用）：

```json
{"peak_vram": 123456789}
```

- 路径：`<workdir>/resource_monitor/self_report.json`（Runner 也注入 `ORCH_SELF_REPORT_PATH`）；
- 单位：字节；`peak_vram_bytes` 可作为同义字段；
- 不写：不报错，使用整卡 device-delta 近似；无法归因时 summary/index 的显存峰值是 `null`/unknown，不会写成 0；
- 写但格式非法：Runner 记录 warning，忽略该文件，任务继续。

#### 2.4.1 任务级 VRAM 归因与回退

Runner 选择任务 `summary.json` 中 `vram_bytes` 的顺序：

1. **已验证的 PID 归因**：启动前探针确认 NVML PID 与编排器 PID 可对齐，且本任务进程树有匹配 PID、per-PID 显存和 > 0 → `source=pid`；
2. **有效的 `self_report.json`**：PID 不可用或当前任务没有匹配 PID 时优先采信，`source=self_report`；
3. **整卡 device-delta**：Runner 在 `Popen` 前记录目标卡 `used`；TaskMonitor 采 `now - baseline`，仅当该卡 NVML GPU 进程数恰好为 1 时采信，`source=nvml_delta`；
4. **unknown**：没有匹配 PID、没有 self-report、无法取得基线、NVML 不可用，或同卡存在多个 GPU 进程时，`vram_bytes=null`、`source=unknown`；predictor 使用准入估计并记录 `vram_known=false`，不会把 unknown 当成 0。

启动前探针配置：

```yaml
monitor:
  pid_probe:
    enabled: true
    attempts: 3
    required_matches: 2
    hold_s: 5.0
    timeout_s: 20.0
    memory_mib: 256
    python: null   # null = 核心 Python；需要能 import torch 并初始化 CUDA
```

探针会启动短生命周期 CUDA 进程，分配显存并持有 `hold_s`，检查探针 PID 是否出现在 NVML process list。成功的探针必须全部匹配，且至少有 `required_matches` 个；否则保持 unknown 并走上面的回退。探针环境不可用、显存不足或 `python` 无法初始化 CUDA 只记为 inconclusive，不会阻塞实验。

TaskMonitor 在每个采样点仍会计算并保存 `pid_vram_bytes` 候选；PID 模式未确认时只是不采用。不同场景：

| 场景 | 当前结果 |
|---|---|
| 探针匹配，任务 PID 也在 NVML 中 | PID 模式，per-PID 求和 |
| 探针匹配，但当前任务暂时没有匹配 PID | 回退 self-report / device-delta / unknown |
| 探针 unknown / mismatch | 回退 self-report / device-delta / unknown |
| 宿主或 `--pid=host` 且 PID 可见 | 通常探针可匹配，进入 PID 模式 |
| 容器 PID namespace 隔离 | 探针 PID 不可见，回退 |
| 同卡多任务并行 | PID 模式时每个任务独立；否则 self-report 是精确来源 |
| 任务很短，未覆盖采样 | 可能 unknown 或采样峰值偏低；建议 self-report |

最简单的 PyTorch 保存方式（在任务根进程退出前执行；字节）：

```python
import json
import os
from pathlib import Path

import torch

if torch.cuda.is_available():
    # max_memory_allocated 是 tensor 分配峰值；若想更接近整卡占用，
    # 可用 torch.cuda.max_memory_reserved()。
    peak_vram = int(torch.cuda.max_memory_allocated())
    report = Path(os.environ["ORCH_SELF_REPORT_PATH"])
    report.parent.mkdir(parents=True, exist_ok=True)
    tmp = report.with_name(report.name + ".tmp")
    tmp.write_text(json.dumps({"peak_vram": peak_vram}), encoding="utf-8")
    os.replace(tmp, report)
```

注意：

- `max_memory_allocated()` 不包含 CUDA context 等整卡开销，可能低于 device-delta；`max_memory_reserved()` 通常更接近整卡占用；
- 只有确认任务确实使用 GPU 时才写；不要在 CPU 任务里固定写 0；
- 子进程写文件时，根进程要等待子进程结束，否则 Runner 可能在文件写完前读取；
- 写临时文件再 `os.replace`，避免半截 JSON。

### 2.5 Runner 注入的环境变量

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

### 2.6 编排器配置

以 `examples/config.example.yaml`（Optuna/TPE）或 `examples/config.grid.example.yaml`（网格）为模板。两种模式共同需要改：

- `experiment_root`
- `study.storage` / `study.name` / `study.direction`
- `source.module` / `build_task` / `family` / `config_format`
- `base_dir`（相对路径基准）
- `scheduler.placement_policy`（见下）
- `scheduler.vram_reserve_mib`（每卡固定外部显存余量）
- `scheduler.max_running` / `scheduler.max_running_per_device`（全局/每卡并发上限；null = 不限）
- `device_indices`（只使用部分物理 GPU，如 `[0, 1, 2, 5]`；启动时用 NVML 解析 UUID/总显存；与 `devices` 互斥）
- `max_pending` / `max_outstanding`（队列深度 / queued + running 总数；见下）
- `monitor.pid_probe`（PID 精确归因探针；见 §2.4.1）
- `host_mem`（host 外部/保留余量；按机器校准）
- `dashboard`（如需要）

按模式追加：

- **Optuna/TPE**：`source.kind: optuna`、`source.suggest`；`target_trials` / `increment_trials` 最多一个非 null（或都为 null 无上限）；`count_mode` / `max_asked`；`cold_start.per_device`；并发 ask 时务必设置 `max_outstanding`（见下）。
- **网格**：`source.kind: grid`、`source.grid`、`source.replicates`；`target_trials` / `increment_trials` 都留 null；默认 ramp，设置 `cold_start.enabled=true` 且 `per_device>0` 可改用 K 轮冷启动。

选卡策略 `scheduler.placement_policy`（只影响放得下的卡之间的选择）：

- `least_loaded`（默认）：剩余显存最大（实测 used 与运行中预留取较大值）；
- `best_fit`：剩余最小但放得下；
- `first_fit`：device index 最小的可放卡；
- `round_robin`：设备轮转；
- `by_utilization`：GPU 利用率最低，无利用率数据时回退 `least_loaded`。

任务启动时按预测峰值加入 reservation；running 任务的生命周期内不得被新任务挤占预约资源。任务成功、失败、超时、OOM、取消或启动失败后释放。`host_mem.reserve` 和 `scheduler.vram_reserve_mib` 是固定外部 headroom；已启动任务不驱逐、不为新外部任务让路。`scheduler.max_running` / `max_running_per_device` 可额外限制全局/每卡同时运行任务数，冷启动、ramp、normal 都受约束。

`max_pending` 只限制队列深度（已 ask、尚未进入 running）；`max_outstanding` 限制已 ask 未完成（queued + running）总数，`null` 时回退为 `max_pending`。它同时限制在飞任务总数：若 `max_outstanding` 小于 `max_running` 允许的并发，实际只会跑到 `max_outstanding` 个任务。TPE 模式下每个 `ask()` 都会创建一条 RUNNING trial，未完成 trial 太多会让采样器反复看到同一个已完成集合；因此并发 ask 时应显式设置 `max_outstanding`。`OptunaTaskSource` 默认创建 `TPESampler(constant_liar=True)`，让 RUNNING trial 以虚拟目标参与建模；旧版 Optuna 不支持该参数时记录 warning，并依赖 `max_outstanding` 限制未完成 trial。纯类别空间即使没有重复 trial，也可能出现重复配置；必要时给搜索空间增加有意义的连续维度。

### 2.7 Python 环境

- 编排器核心环境需要：`psutil`、`PyYAML`、`optuna`；GPU 监控需要 `nvidia-ml-py`；面板需要 `fastapi`/`uvicorn`；HPO 面板需要 `optuna-dashboard`。
- 任务子进程可以使用**另一个** Python/conda 环境：在 `build_task` 的 `command` 里写那个环境的解释器路径，或用 `conda run -n your_env ...`。
- 当前没有“自动激活 conda env / 每任务 venv”的功能，调用者自己解决。

### 2.8 流水线设计约束

MUST：

- 业务产物写 `ORCH_EXPERIMENT_DIR`；不要依赖 `cwd`；
- 写 `ORCH_RESULT_PATH`，成功退出码 0，失败非 0；
- 根进程等待子进程；不要 nohup/daemon；
- 不覆盖设备 env；用相对 `cuda:0` / `npu:0`；
- 不修改原始 sh/源码；需要时复制到 `<experiment_dir>/.orchestrator/` 再运行，命令指向副本，`cwd` 保持配置的启动目录；注意 `$0`/`dirname "$0"` 会变；
- 不写 study DB/state/index/其他任务目录。

SHOULD：`set -euo pipefail`、失败也写 result、临时文件放实验目录并清理、日志走实验目录或 stdout/stderr。

> 提示：共享数据集建议只读；这是使用习惯，不是编排器要求。不要求外围记录脚本版本/hash，也不引入文件锁。

### `cwd` 与 `$0`

Runner 内部是 `Popen(command, cwd = TaskSpec.cwd or base_dir)`：

- `cwd` 只影响相对路径解析；
- `$0` 是 `command` 的 argv[0]，由调用路径决定，不受 `cwd` 影响；
- `source` 时 `$0` 是调用 shell，不是被 source 的脚本；用 `${BASH_SOURCE[0]}`；
- 复制脚本到 `.orchestrator/` 后，若脚本用 `dirname "$0"`/`BASH_SOURCE` 找同级资源，会从副本目录找，可能找不到。

处理：原地运行原脚本（最稳）；或复制脚本和同级资源；或让脚本用 `PIPELINE_HOME`/绝对路径/`ORCH_EXPERIMENT_DIR` 定位。不要用 `cwd` 去修复 `$0`，它改不了 argv[0]。编排器不复制/改写脚本，也不感知 `$0`。

当前系统强制 result/退出码、设备 env、任务目录唯一、active-run；**输出位置和脚本只读主要靠调用者遵守**。详见 [examples/README.md](../../examples/README.md)。

### 2.9 停止与清理

从任意终端停止：

```bash
python -m orchestrator.stop --config <CONFIG_PATH> --dry-run
python -m orchestrator.stop --config <CONFIG_PATH> --yes
python -m orchestrator.stop --root <EXPERIMENT_ROOT> --yes
```

- 停止顺序是核心优先：先让核心取消队列/运行中任务，再兜底清理试次；否则先杀试次会被调度器重拉。
- 试次归属使用进程组（Runner `start_new_session=True`，`state.json` 记录 `pgid`），不使用项目侧的参数名/命令行字符串匹配。
- 被中断的试次产物是残缺的：`result.json` 可能缺失，日志/中间文件可能不完整，不能当作有效结果。
- grid 模式：失败、跳过和取消都会写入终态（FAIL/PRUNED），续跑会视为已覆盖；要重试被 stop 打断的格子，换新的 `study.name` + `storage` + `experiment_root`。
- `--keep-panels` 保留只读资源/HPO 面板；面板可以独立重启，不参与数据写入。
- 只是暂时不想开新任务时用 `python -m orchestrator.pause --config <CONFIG_PATH>`（或 `orchestrator/pause` 文件）；运行中继续，`--resume` 后继续生成/启动。pause 不是 checkpoint，重启 core 后未完成任务不会恢复。
- 不要在流水线内部 `pkill` 自己的进程或编排器进程；停止由 `orchestrator.stop` 统一处理。

## 3. 怎么放置、怎么调用

### 3.1 仓库放置与目录关系

本仓库是**独立依赖**，不是业务项目的一部分。接入时不需要复制或修改本仓库源码，也不需要把业务代码搬进本仓库；两个仓库独立版本管理，通过 adapter + config 连接。

推荐布局：

```
<REPO_ROOT>/              # 本通用编排器仓库：独立版本管理，不修改
<PROJECT_ROOT>/           # 业务代码仓：独立版本管理
  orch_adapter.py         # optuna: suggest+build_task；grid: grid+build_task
  pipeline/...
  configs/
    exp.yaml              # 可以放业务仓，也可以放独立配置目录
<EXPERIMENT_ROOT>/        # 运行产物：tasks/、resource_monitor/、orchestrator/、DB、logs/
```

- 业务仓只提供 adapter、配置和流水线；不要复制一份编排器源码到业务仓后再改。
- 如果本仓库功能不足，优先在本仓库增加能力，或在业务侧适配层兼容；不要在业务仓维护一份改过的编排器副本。
- `<EXPERIMENT_ROOT>` 建议放在两个代码仓之外，避免运行产物污染 Git 仓库。
- `TaskSpec.command` / `cwd` 指向业务仓的脚本和执行目录；`workdir` / `experiment_dir` 在 `<EXPERIMENT_ROOT>` 下由编排器管理。

两种连接方式：

- 把本包装进同一个环境：`python -m pip install -e <REPO_ROOT>`；
- 或让核心进程能找到两边模块：`source.sys_path`（推荐）或 `PYTHONPATH`。

`source.module` 必须能在**编排器核心进程**里 import；不是任务子进程的 sys.path。若使用 `orchestrator.launch`，它会以仓库根目录为 cwd 启动核心，因此外部适配模块要靠 `source.sys_path`、`PYTHONPATH` 或安装包进入 sys.path。

### 3.2 启动

```bash
pip install -r requirements.txt

# 只跑核心
python -m orchestrator.run --config /path/to/your_config.yaml

# 核心 + 资源面板 + HPO 面板
python -m orchestrator.launch --config /path/to/your_config.yaml

# 只起面板
python -m orchestrator.launch --only-panels --config /path/to/your_config.yaml
```

面板端口在配置里（示例 8010 / 8011），绑 `0.0.0.0`，研发局域网、无鉴权。

### 3.3 先做最小验证

1. 用一个 target=1~2 的配置（网格模式用很小的 `grid()` + `replicates=1`）；
2. 先按模式用 `examples.fake_search` 或 `examples.fake_grid` 确认环境通；
3. 再把 `source.module` 换成你的适配模块；
4. 确认任务确实写了 `result.json`，Optuna 里 trial 变成 COMPLETE；
5. 再打开冷启动 K=3、目标数、面板。

## 4. Optuna 语义

- 一个 study = 一个目标 + 一个参数空间 = 当前一个流水线族。
- 适配器先 `study.ask()`，再 `suggest()`，再 `build_task()`。
- 成功：`study.tell(trial, values=objectives)`。
- 跳过 / 取消：`PRUNED`。
- 失败：`FAIL`。
- `queue_state` 会写到 trial user_attr，Dashboard 可看。
- 失败不反馈目标值；`max_asked` 是防不可行配置死循环的安全阀。
- 当前 `study.direction` 只支持单目标 `maximize` / `minimize`，多目标尚未配置化。
- 目标模式：`target_trials`（整个 study 累计）/ `increment_trials`（本次增量）最多一个非 null；两个 null = 无上限，Ctrl+C 或 stop 文件手动停。
- `source.kind=grid` 时目标由网格总数 `len(grid) × replicates` 决定，`target_trials`/`increment_trials` 留空。
- `count_mode` 与目标模式正交：`completed_running` 只数成功/在飞，`asked` 连跳过/失败也数。
- 续跑：同一 study root 加载已有 study，新 trial 继续追加；旧 `RUNNING` 在获得 active-run 租约后自动标 `FAIL`；队列/在飞任务不恢复。
- 同一 study root 只允许一个 active dispatcher；启动会检查 `orchestrator/active_run.json`，发现活跃进程会报错退出；PID 活着但心跳过期默认拒绝，`--force` 才接管。

## 4.1 网格模式（source.kind=grid）

如果你只需要把有限组合完整跑 n 遍，不需要 TPE：

```python
def grid() -> list[dict]:
    return [{"lr": 0.001, "batch_size": 32}, ...]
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

- `build_task` 不变；`suggest` 不需要；
- 每个 `(组合, replicate)` 是一条 study trial，参数固定，不经过 TPE；
- 结果照常写 study、`index.jsonl`、任务目录、资源面板；
- 调度：默认 ramp（先每卡最多 1 个，不等首轮结束），之后正常准入/一卡多任务；`cold_start.enabled=true` 且 `per_device>0` 时先走 K 轮冷启动，再预测装箱；冷启动期间仍跳过 `never_fits` 的格子；
- 空系统都放不下的组合记 `skipped_never_fits`/`PRUNED`，算已覆盖，不强行启动；
- 续跑：扫描 study 的 `phase=grid` + `replicate`/`grid_key`；终态单元格跳过；RUNNING 自动标 FAIL；
- source 枚举完返回 None，实验结束；没有 TPE 阶段；
- grid 参数必须是 scalar/hashable（数字、字符串、布尔等），显式列表能表达条件参数；
- 完整示例：`examples/fake_grid.py` + `examples/config.grid.example.yaml`。

## 5. 当前对调用者的限制与风险

| 限制 | 影响 | 调用者应对 |
|---|---|---|
| 单卡任务 | 任务只能看到一张卡 | 多卡任务需要改调度器或自己在任务内例外处理（当前不建议） |
| 没有每任务环境隔离 | 任务共享宿主机/继承核心 env | 在 `command` 里指定解释器/`conda run`，或用 `env` |
| `build_task` 抛异常会停止生成 | 一次适配器错误会中断 study | 保证 `build_task` 健壮；后续可改成“跳过一个 trial 继续” |
| 失败不自动重试 | 失败任务直接 FAIL | 任务内部重试，或后续加策略 |
| 无重启队列恢复 | dispatcher 崩溃后队列/映射丢失；旧 RUNNING 会标 FAIL | 生产上用 supervisor 守护；不要依赖精确续跑在飞任务 |
| 同 study root 并发 | 无 lock；同时启动会冲突 | active-run 检测会拒绝第二个；仍须遵守单 active |
| 任务目录冲突 | 同一 study 重置/不同 study 共用 root 时 trial 号可能重复 | 一个 study root 一个 study；任务目录 `exist_ok=False` 会报错 |
| 无抢占 | 大任务可能等很久 | 目前接受；可加 head 等待上限/抢占（未来） |
| 目标数略超/略少 | `completed_running` 受在飞/失败影响 | 你已接受；可加 `asked` 模式或后续精确计数 |
| 无 cgroup/Job Object | 资源靠准入 + 看门狗 | 生产上可加硬隔离（未来） |
| Ascend 监控未实现 | 昇腾只有 env 接口 | 需要补 DCMI/npu-smi 采样 |
| GPU 路径未在实卡验证 | NVML 代码未实测 | 先在目标 GPU 机器跑小规模验证 |
| 共享宿主外部占用 | 只能近似估计 | 留足 reserve，观察系统流 |
| 无认证 | 面板对局域网开放 | 研发网络；如外网加反代/认证 |
| Launcher 前台 | 关终端可能带走进程 | 用 tmux/nohup；后续 `--detach` |
| Dashboard 基础 | 无任务详情交互/复杂图表 | 当前够看运行状态；后续增强 |
| 短任务监控可能采不到峰值 | 极短任务资源估计偏低 | 任务有最短时长，或调小采样间隔 |
| 进程 daemon 化会逃逸 | 监控/清理丢失 | 流水线根进程要 wait 所有子进程，不要 nohup/daemon |
| 容器内进程 PID 与 NVML 不一致 | per-process 显存无法直接归因 | 启动前 PID 探针不匹配时回退 device-delta/self-report；同卡多任务建议写 `self_report.json` |
| 显存无法归因 | 记录 unknown，predictor 用估计值 | 不要假装是 0；必要时任务自报峰值 |

## 6. 最小接入 checklist

- [ ] 适配模块在核心 `sys.path` 里（安装或 `PYTHONPATH`）
- [ ] 选择 `source.kind`：`optuna` 提供 `suggest(trial) -> dict`；`grid` 提供 `grid() -> list[dict]`
- [ ] `build_task(...) -> TaskSpec`
- [ ] 任务命令读 config、写 `result.json`
- [ ] 业务产物写到 `experiment_dir`
- [ ] 设备只通过 env 给，任务内用相对索引
- [ ] 同卡多任务或任务自身多 GPU 进程时，考虑写 `self_report.json`（可选）
- [ ] 需要固定执行目录时设 `TaskSpec.cwd`（相对 `base_dir`）
- [ ] 确认 `scheduler.placement_policy` 与负载匹配（默认 `least_loaded`）
- [ ] 确认 `monitor.pid_probe.python` 能 import torch；不可用时知道会自动回退
- [ ] Optuna：明确 `target_trials`（累计）或 `increment_trials`（增量），最多一个非 null
- [ ] 网格：`target_trials`/`increment_trials` 都留 null，设置 `replicates`，确认 `grid()` 非空
- [ ] 任务进程树在根进程退出前结束（不要 daemon）
- [ ] 先 target=1~2 跑通，再开冷启动/目标数/面板
- [ ] 按机器校准 `host_mem` reserve、K、timeout
- [ ] 明确是否需要多卡/多机/重试/重启恢复（当前不支持）

## 7. 参考

- 最小适配示例：`examples/fake_search.py`（Optuna/TPE）、`examples/fake_grid.py`（网格）
- 配置模板：`examples/config.example.yaml`、`examples/config.grid.example.yaml`
- Runner 契约：`docs/reference/design_detailed.md` §3、§6
- 调度/预测：`docs/reference/design.md`
