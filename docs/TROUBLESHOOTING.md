# 故障排查

> 读者：操作者 / 维护者 ｜ 状态：当前 ｜ Owner: 项目维护者 ｜ 更新触发：新故障、支持问题、行为变化

先看三处：

1. `<EXPERIMENT_ROOT>/logs/core.log`
2. `<EXPERIMENT_ROOT>/orchestrator/state.json`（`mode`、`counts`、`watchdog`）
3. `<EXPERIMENT_ROOT>/resource_monitor/index.jsonl`（最近任务状态/错误类型）

## 1. 快速索引

| 现象 | 先查 | 常见原因 / 处理 |
|---|---|---|
| `ModuleNotFoundError: your_project.orch_adapter` | `core.log`；`source.module`/`sys_path` | `module` 写了路径；适配目录不在 `sys.path`；见 §2.1 |
| `source.sys_path entry is not a directory` | 配置里的 `sys_path` | 路径拼错；相对路径按配置文件目录解析 |
| 配置校验错误 | 报错字段 | `count_mode`、`config_format`、端口、比例等越界；对照 `examples/config.example.yaml` |
| 资源面板 8010/8011 起不来 | `logs/resource_panel.log`、`logs/hpo_panel.log` | 端口占用；`optuna-dashboard` 未安装；见 §2.2 |
| 资源面板没数据 | 面板 `--root`；`state.json` 是否存在 | 指错实验根目录；core 没启动 |
| 任务 `missing_result` | 任务 `logs/stderr.log`；`ORCH_RESULT_PATH` | 任务没写 `result.json`；相对路径错；见 §2.3 |
| 任务 `nonzero_exit` | 任务 stdout/stderr；退出码 | 任务自身失败；看日志 |
| `vram_oom` | `index.jsonl` 的 `peaks.vram_bytes`；`nvidia-smi` | 预测偏低或同卡任务过多；见 §2.4 |
| 任务显存峰值全 0 / unknown | `summary.json` 的 `vram_bytes.source` | 容器 PID 不匹配/同卡多进程；写 self-report 或看 §2.4 |
| PID 探针没有进入 `pid` 模式 | `state.json` 的 `scheduler.vram_attribution`、`core.log` | 探针 Python 无 torch/无显存/PID 不可见；自动回退 |
| 总是选第一张卡 / 多卡不均衡 | `state.json` 的 `scheduler.placement_policy` | 默认应为 `least_loaded`；见 §2.23 |
| host 峰值远高于物理占用 | `summary.json` 的 `host_mem_bytes.source` | PSS 不可用回退 RSS；COW 共享页会重复计数；见 §2.4 |
| 任务一直等到结束才启动 / 资源被永久占用 | `scheduler.reservations` | 检查预约是否在 finalize 释放、是否 overcommitted；见 §2.25 |
| 任务放得进但整机响应慢 / 吞吐下降 | `scheduler.max_running`、`running_by_device` | 并发过高；设置全局/每卡上限；见 §2.26 |
| TPE 反复给出相同配置 / 重复率高 | `state.json` 的 `max_outstanding`；study 的 trial 参数 | 未完成 trial 过多；`constant_liar` 是否生效；见 §2.27 |
| `orchestrator.stop` 说已停止但 GPU 仍忙 | `state.json`、`active_run.json`、`panels.json` | marker 缺失/PID 复用/容器可见性；见 §2.28 |
| `orchestrator.stop` 报 `refusing to kill` / identity mismatch | `active_run.json` 的 pid/starttime | PID 已被复用；确认后用 `--force` 扫描；见 §2.28 |
| `orchestrator.stop` 后仍有残留进程 | `--dry-run` 输出、退出码 2 | 权限不足/不可中断状态/状态文件过期；见 §2.28 |
| `--keep-panels` 后面板还是退出 | `keep_panels`、`panels.json`、launcher 是否为新版本 | 旧 launcher 不识别标记；升级或用 stop 重启面板；见 §2.28 |
| `device_indices` 启动报 NVML/索引不可用 | `core.log`、`nvidia-smi -L` | `monitor.enable_gpu=false`、驱动/NVML 不可用、索引越界；见 §2.29 |
| `devices` 与 `device_indices` 同时配置 | 配置校验错误 | 两者互斥，只留一个；见 §2.29 |
| 只配置了部分卡但任务仍用别的卡 | 任务是否覆盖 `CUDA_VISIBLE_DEVICES` | Runner 只注入选定 UUID；任务内部不要重设；见 §2.29 |
| 创建 pause 后仍 ask/启动新任务 | `state.paused`、`pause`/`drain`/`stop` 文件 | 路径不对/同时有 drain/旧版本；见 §2.30 |
| 重启 core 后仍不生成 trial | `orchestrator/pause` | pause 文件不会自动删除；resume 或删文件；见 §2.30 |
| Study throughput 曲线为空/不更新 | `/api/throughput`、`index.jsonl`、`state.json` | 只统计 succeeded；面板进程需重启；见 §2.31 |
| `host_oom_guard` | `state.json` 的 `watchdog`；`system.jsonl` | 宿主内存不足；reserve/并发/外部占用；见 §2.5 |
| `timeout` | 任务日志；`timeout_s` | 流水线卡住；超时太短 |
| 任务用错卡 | 任务是否覆盖 `CUDA_VISIBLE_DEVICES` | 任务内部重设 env / 用物理卡号；见 §2.6 |
| 进程残留 / 监控丢失 | 任务是否 daemon/nohup | 根进程没有 wait 子进程；见 §2.7 |
| SQLite `database is locked` | 是否多个 core / 多个写者 | 单 dispatcher；WAL；不要多写者；见 §2.8 |
| study direction 不匹配 | `core.log` / Optuna 报错 | 同名 study 已存在且方向不同；换名字或慎重处理旧 study |
| `build_task` 异常后不再生成 | `core.log` 的 traceback | 适配器 bug；当前会停止生成；见 §2.9 |
| 任务启动很慢/吞吐低 | `state.scheduler.min_start_interval_s` | 启动间隔设置过大；见 §2.17 |
| 启动报 `another dispatcher appears...` | `orchestrator/active_run.json` | 已有 active core；见 §2.18 |
| 启动报 `task experiment directory already exists` | study root / trial id | study root 复用/重置；见 §2.19 |
| 目标模式报错 | `target_trials` / `increment_trials` | 两个都非 null；见 §2.20 |
| 网格报 `grid() returned no combinations` | `source.grid` 函数 | 返回空列表；见 §2.21 |
| 网格报参数必须 scalar/hashable | `grid()` 返回值 | 网格值不能是 list/dict；见 §2.21 |
| 网格重开显示 0 个新 trial | study 的 grid user attrs | 所有单元格已覆盖；见 §2.21 |
| 目标数明显偏少/偏多 | `state.json` 的 `counts`、`count_mode` | 失败/跳过/在飞；`completed_running` 语义；见 §2.10 |
| 大量任务 `skipped_never_fits` | `index.jsonl` 的 `estimate` | 预测默认值/历史估计超过设备容量；见 §2.11 |
| 磁盘满 | `du -sh <EXPERIMENT_ROOT>` | `runs/` 增长；采样/日志保留；见 §2.12 |
| Windows `bash: script not found` | 任务的 `cwd`/脚本路径 | 相对路径相对 `cwd`；用绝对路径或 `TaskSpec.cwd`；见 §2.13 |
| 任务找不到 conda/Python | `command` 里的解释器 | 核心 env ≠ 任务 env；用绝对解释器/`conda run`；见 §2.14 |
| 面板 503 / 连不上 | 代理设置；端口 | Windows 代理；`curl --noproxy "*"`；端口未监听 |
| HPO 面板把排队显示成 RUNNING | Optuna 语义 | `study.ask()` 即 RUNNING；用 `queue_state` user_attr；见 §2.15 |
| core 不停 / 不启动 | `<root>/orchestrator/stop`、`drain` | 残留 stop/drain 文件；core 启动时会清理；见 §2.16 |
| 创建 drain 后仍在生成 trial | `core.log`、`state.json.stop_asking` | 检查 stop 是否同时存在、drain 路径/权限；见 §2.16 |
| `state.json` 不更新 | `core.log` | core 崩溃/被强杀；重启；当前无队列恢复 |
| launcher 起来后马上退出 | `core.log`；target 很小 | 短实验 core 先结束，面板随后被收；长实验正常；见 §2.17 |

## 2. 常见问题详述

### 2.1 适配模块 import 失败

`source.module` 是点号模块名，不是路径。三种修法：

```yaml
source:
  module: your_project.orch_adapter
  sys_path:
    - ../your_project        # 相对配置文件，或绝对路径
```

或：

```bash
PYTHONPATH=/path/to/your_project python -m orchestrator.run --config <CONFIG_PATH>
# 或
python -m pip install -e /path/to/your_project
```

单文件 `orch_adapter.py`：`module: orch_adapter`，`sys_path` 指向它的父目录。详见 [INTEGRATION_GUIDE.md](./INTEGRATION_GUIDE.md)。

### 2.2 面板端口/依赖

- 端口占用：
  - Windows：`netstat -ano | findstr :8010`
  - Linux：`lsof -i :8010`
  - 改配置里的 `dashboard.resource_port` / `hpo_port`。
- `optuna-dashboard` 未安装：`pip install optuna-dashboard`；launcher 会告警但 core 继续。
- 面板 `--root` 必须是实验根目录（含 `orchestrator/state.json`）。

### 2.3 `missing_result` / 任务结果无效

任务必须在 `ORCH_RESULT_PATH`（或 `TaskSpec.result_path`）写：

```json
{"status":"ok","objectives":[0.87]}
```

检查：

- 任务是否真的写文件；
- 路径是否相对；Runner 会把相对 `result_path` 解析到 `workdir`，但任务命令里的相对路径是相对 `cwd`；
- 是否退出码非 0；
- 是否 OOM/被杀，任务没机会写结果。

### 2.4 `vram_oom` / 任务显存为 0 或 unknown

- 看 `index.jsonl` 的 `peaks.vram_bytes`、`vram_source` 和 `estimate`；
- 看任务 `summary.json` 的 `host_mem_bytes.source`：
  - `pss`：首选，按共享页比例计入；
  - `rss`：PSS 不可用时的回退，可能把 COW 共享页重复计 4–5 倍；
  - `unknown` / `peak: null`：没有有效 host 样本，predictor 只做默认/family 回退，不能写成实测。
- 看任务 `summary.json` 的 `vram_bytes.source`：
  - `pid`：启动前 probe 已确认 PID 可对齐，本任务使用进程树 per-PID 求和；
  - `self_report`：任务自报峰值；
  - `nvml_delta`：整卡 used 增量，仅在该卡只有一个 GPU 进程时使用；
  - `unknown` / `peak: null`：无法归因，**不是 0**；predictor 会使用准入估计，不会把任务当成低占用。
- 启动前 PID probe 的状态在 `state.json` 的 `scheduler.vram_attribution`；探针需要能 import torch 的 `monitor.pid_probe.python`。容器 PID namespace 隔离时 probe PID 不会出现在 NVML，自动回退；不要用容器内 PID 硬匹配宿主进程。任务可在结束前写 `ORCH_SELF_REPORT_PATH`（`<workdir>/resource_monitor/self_report.json`）：
  ```json
  {"peak_vram": 123456789}
  ```
- 预测偏低时，先确认 `host_known`/`vram_known` 为 true；没有实测时提高 `safety_factor` 只能影响最终估计，不能修复历史。默认值保持原配置，部署方需按任务校准 `predictor.default_host_mib` / `default_vram_mib`。
- OOM 记录只保留观测下界；如果看到 estimate 自己逐次增长，检查旧 schema/旧 records，不能把 estimate 回填成实测。
- 多卡不均衡时先确认 `scheduler.placement_policy`；默认 `least_loaded`。当前没有 `max_tasks_per_gpu` 参数；临时可把配置 `devices[].total_vram_bytes` 调小来减少同卡装箱（谨慎，会降低吞吐）；
- 显存 OOM 只影响单个任务；失败会作为删失样本回灌预测器；
- 昇腾/实卡 NVML 未验证，先在目标机器小规模测试。

### 2.5 `host_oom_guard` / 宿主内存低

- `state.json` 的 `watchdog.below_hard` 持续增长；
- `system.jsonl` 的 `host_available_bytes` 低于 `reserve_bytes`；
- 处理：
  1. 停止新任务（准入会自动阻止）；
  2. 降低并发/`max_pending`，或暂时停掉部分任务；
  3. 按机器调整 `host_mem.reserve_gib` / `reserve_ratio` / `hard_ratio`；
  4. 检查共享宿主是否有别的进程占用；
- 看门狗会杀掉占用最大的任务并标记 `host_oom_guard`；该任务不会写正常结果。

### 2.6 任务用错卡 / 看不到卡

- Runner 在子进程 env 里**只设一次** `CUDA_VISIBLE_DEVICES=<uuid>`（或昇腾 `ASCEND_RT_VISIBLE_DEVICES`）；
- 任务内部不要再设置 `CUDA_VISIBLE_DEVICES`，也不要用物理卡号 `torch.cuda.set_device(gpu_id)`；
- 任务内应看到 `cuda:0` / `npu:0`；
- 容器里以容器内视角为准；不要映射回宿主物理索引。

### 2.7 进程残留 / 监控丢失

- Monitor 跟踪 Runner 的根进程树；如果任务用 `nohup`/daemon 把子进程放走，监控和清理会丢失；
- 流水线根进程应 `wait` 所有子进程，正常退出；
- 超时/取消时 Runner 会杀进程树；强杀 core 不会自动清理所有子进程（Windows 尤其）。

### 2.8 SQLite `database is locked`

- 一个 study 只允许一个 dispatcher 写；
- WAL 已启用（`PRAGMA journal_mode=WAL`），Dashboard 可并发读；
- 不要同时跑多个 core 指向同一个 `optuna.db`；
- 不要手动编辑 SQLite；
- 如果 DB 损坏，先备份，再考虑新 study 名；不要直接删正在用的 DB。

### 2.9 `build_task` 异常导致停止生成

当前 `Dispatcher._maybe_ask` 捕获 `source.ask()` 异常后会把 `stop_asking=True`，实验会停止生成新 trial。处理：

- 看 `core.log` traceback；
- 修适配器（常见：`build_task` 返回值不是 `TaskSpec`、路径不存在、命令为空）；
- 重启 core；队列不会恢复，未完成任务需重新生成。

### 2.10 目标数偏少/偏多

`completed_running` 的停止条件是 `completed + 实际运行中 >= target`：

- 失败/跳过不计入 completed，可能最终 completed < target；
- 停止时在飞任务会导致 completed 略超；
- 要按“提问数”封顶，用 `count_mode: asked`；
- 防止不可行配置死循环，设置 `max_asked`。

### 2.11 大量 `never_fits`

- 预测需求超过最大单卡容量或 host 容量；
- 常见于空历史时的默认 `predictor.default_vram_mib` 过大；
- 处理：增加冷启动样本、降低默认值、检查 `devices[].total_vram_bytes`、或先用 `asked` 模式观察。

### 2.12 磁盘增长

- `resource_monitor/samples.jsonl` 每 1s 一条；长实验会大；
- 定期归档/删除 `runs/<old>`；
- 可调大 `monitor.interval_s`、调小 `flush_every_samples` 不影响体积（只影响落盘频率）；
- 不要删除正在运行的实验目录。

### 2.13 Windows Git Bash 路径

- `TaskSpec.cwd` 是执行目录；命令里的相对脚本路径相对 `cwd`；
- 优先用绝对路径；
- Python 侧用 `Path`；Git Bash 的 `/d/...` 与 Windows `D:\...` 不要混用；
- `bash` 必须在 PATH；conda 环境要在 Git Bash 里先激活，或在 `command` 里用绝对解释器。

### 2.14 任务环境与核心环境不同

- 核心进程需要 `orchestrator` + 适配模块；任务子进程可以用另一个 Python/conda；
- 在 `build_task` 的 `command` 里写目标解释器，例如：
  ```python
  command=["/path/to/env/bin/python", "train.py", ...]
  # 或 ["conda", "run", "-n", "<ENV_NAME>", "python", "train.py", ...]
  ```
- 当前没有自动激活 conda env 的功能。

### 2.15 HPO 面板显示排队为 RUNNING

`study.ask()` 一调用 trial 就是 RUNNING；排队中的 trial 在 Optuna 侧也是 RUNNING。资源面板的 `queue` 才是真实排队状态；为避免混淆，可以看 trial 的 `queue_state` user_attr。

### 2.16 停止文件 / drain / core 不停

- 强制停止文件：`<EXPERIMENT_ROOT>/orchestrator/stop`；会取消队列/运行中任务；
- 排空文件：`<EXPERIMENT_ROOT>/orchestrator/drain`；只停止生成新 trial，让队列/运行中任务跑完，不产生 cancelled；
- core 启动时会删除残留 `stop` 和 `drain` 文件；如果 core 不启动，先检查这些文件/权限；
- 如果 `drain` 已创建但还在生成任务：看 `core.log` 是否有 drain 日志、`state.json.stop_asking` 是否为 true；确认没有同时存在的 `stop`；
- `stop` 优先于 `drain`；两者都存在时按强制停止处理；
- launcher 的 `Ctrl+C` 会写 stop 文件并等待 core；超时后才 terminate；
- 强杀 core 会留下 RUNNING trial 和可能的子进程。

### 2.17 任务启动被节流

- `min_start_interval_s` 是**全局**最小启动间隔；0 表示不限制；
- 看 `state.json` 的 `scheduler.last_start_ts` / `next_start_ts` / `start_gate_blocked`；
- 设置过大会拉长冷启动、降低吞吐；确认不需要错峰后调小/设 0；
- 它不影响任务内部执行时间，只影响调度器下一次 `_start_task` 的时间。

### 2.18 Active-run 检测报错

启动时如果看到：

```text
another dispatcher appears to be running on this study root ...
```

说明 `<experiment_root>/orchestrator/active_run.json` 的 PID 还活着、心跳还新鲜。

- 先去对应机器确认那个 dispatcher 是否真的在跑；
- 在跑：不要再启动第二个，等它结束或停掉它；
- 确认是残留/卡死：PID 活着但心跳过期，默认会拒绝；确认无风险后加 `--force` 接管；
- 接管会把 study 里旧 `RUNNING` trial 标 `FAIL`。

不要手删活跃进程的 marker；那会绕过检测、造成双写。

### 2.19 `task experiment directory already exists`

任务目录是 `<experiment_root>/tasks/trial-XXXXXX`，用 `exist_ok=False` 创建。

常见原因：

- 不同 study 共用同一个 `experiment_root`；
- study 被删除/重置后 trial 号从 0 重新开始；
- 旧目录没有清理。

处理：一个 study 一个 root；需要重跑就换新 root，或确认旧数据可清理后再处理。不要直接覆盖旧任务目录。

### 2.20 目标模式配置

- `target_trials`：整个 study 累计目标；
- `increment_trials`：本次 dispatcher 增量目标；
- **最多一个非 null**；两个都非 null 会校验失败；
- 两个都为 null = 无上限：启动打 warning，`Ctrl+C` 一次或 stop 文件结束；
- `count_mode` 与目标模式正交：`completed_running` 只数成功/在飞，`asked` 连跳过/失败也数。

### 2.21 网格模式

- `source.kind=grid` 不经过 TPE；没有 “网格之后 TPE” 阶段，这是设计行为。
- `grid()` 必须返回非空 `list[dict]`；参数值必须是 scalar/hashable（数字、字符串、布尔等），条件参数用显式组合列表。
- 目标由 `len(grid) × replicates` 决定，`target_trials`/`increment_trials` 留空。
- 默认 ramp（每卡最多 1 个，不等首轮结束）；`cold_start.enabled=true` 且 `per_device>0` 时优先 K 轮冷启动，可在 `state.json` 的 `cold_start.active` / `scheduler.ramp_one_per_device` 观察。
- 空系统都放不下的格子记 `PRUNED`/`skipped_never_fits`，算已覆盖；这是“尝试过”的例外，不会强行启动；网格冷启动期间同样如此。
- 同一 study root 重开时，已终态的格子会跳过；如果全部覆盖，会出现 0 个新 trial，这是正常的。
- 修改 grid 值后如果和 study 里已有 trial 的分布不兼容，Optuna 会报 “dynamic value space”；换新 study root 或保持 grid 值集合一致。

### 2.22 Launcher 起来后很快退出

如果 `target_trials`/`increment_trials` 很小、任务很短，core 可能在面板完成启动前就结束，launcher 会按设计收掉面板。这是正常行为；长实验不会。要验证面板，让 core 跑久一点或用 `--only-panels` 指向已有实验根目录。

### 2.23 选卡策略

`scheduler.placement_policy` 只决定“已经放得下的卡里选哪张”，不改变准入的显存/host 余量判断：

- `least_loaded`（默认）：选剩余显存最大的卡（实测 used 与运行中预留取较大值）；推荐用于多卡均衡。
- `best_fit`：选剩余最小但放得下；适合紧打包，但估算偏小时容易继续挤同一张卡。
- `first_fit`：device index 最小的可放卡。
- `round_robin`：设备轮转。
- `by_utilization`：GPU 利用率最低；没有利用率数据时回退 `least_loaded`。

看 `state.json` 的 `scheduler.placement_policy` 和 `decisions.jsonl` 的 `device_id` 确认实际选择。升级后默认从 `best_fit` 变为 `least_loaded`；需要旧行为时显式配置 `best_fit`。

### 2.24 PID 探针未生效

启动时探针会在 source/任务之前运行，结果写入 `state.json` 的 `scheduler.vram_attribution`。常见原因：

- `monitor.pid_probe.enabled=false`：手动关闭；
- `monitor.pid_probe.python` 或核心解释器没有 torch / CUDA：探针记 inconclusive，自动回退；
- 没有空闲 CUDA 设备或探针分配显存失败：自动回退；
- 容器 PID namespace 与宿主不一致：探针 PID 不出现在 NVML，属于预期回退；
- 有 probe 成功分配但 PID 没匹配：按设计不进入 `pid` 模式。

探针失败不会阻塞实验；需要 PID 精确归因时，先确认 `python -c "import torch; torch.cuda.is_available()"` 在探针解释器里可用，并检查 `core.log` 的 `PID probe` 日志。

### 2.25 Reservation 不释放 / 任务一直等到内存空出来

- 看 `state.json` 的 `scheduler.reservations`：`host_reserved_bytes`、`vram_reserved_bytes`、`overcommitted`、每任务明细。
- reservation 在任务成功/失败/超时/OOM/取消/启动失败后释放；如果任务已结束仍占账，查 `core.log` 和 `_finalize_result` 路径。
- 冷启动任务可以 `forced=true`、`overcommitted=true`；这是测量阶段的预期行为，任务结束后应释放。普通任务不应强制 overcommit。
- 如果实际峰值超过预约，ledger 会上调预约；除非已有任务结束释放，否则新任务会等待，这是设计行为。
- `scheduler.vram_reserve_mib` 和 `host_mem.reserve` 是固定外部 headroom；如果外部任务持续增长，静态余量可能不够，只能停止新启动，不驱逐已启动任务。

### 2.26 吞吐下降 / 整机响应变慢

reservation 只保证 host/VRAM 不超预算，不保证 CPU/IO/GPU 不争抢。多个任务“还放得下”时仍然可能把 CPU、IO 或 GPU SM 拉满：

- 看 `state.json` 的 `scheduler.running_by_device` 和总 `counts.running`；
- 先设置 `scheduler.max_running` 或 `max_running_per_device`，只限制新启动，不驱逐；
- 再用 `uptime`、`vmstat 1`、`iostat -x 1`、`nvidia-smi`、`ps` 确认 CPU load、iowait、GPU util；
- 任务侧限制 `OMP_NUM_THREADS` / `MKL_NUM_THREADS` / DataLoader workers；
- 不要用 `min_start_interval_s` 代替并发上限；它只控制启动间隔，不控制同时在跑的任务数。

### 2.27 TPE 重复采样 / 大量相同配置

现象：并发运行多个任务时，TPE 反复给出同一组参数；study 里大量 RUNNING，但已完成 trial 的配置重复率高，尤其是纯类别搜索空间。

原因：`study.ask()` 一调用 trial 就是 RUNNING。`constant_liar=False` 时 TPE 建模看不到这些 RUNNING trial；如果同时 ask 出几十个 trial，每次采样看到的已完成集合几乎相同，就会反复选同一个配置。

当前行为：

- `OptunaTaskSource` 默认创建 `TPESampler(constant_liar=True, ...)`，RUNNING trial 以虚拟目标参与建模；
- `max_outstanding` 限制已 ask 未完成（queued + running）总数，`null` 时回退为 `max_pending`；
- 旧版 Optuna 不支持 `constant_liar` 时，`core.log` 会记录 warning，并仅依赖 `max_outstanding` 限制重复。

处理：

```yaml
max_pending: 2          # 队列深度
max_outstanding: 8      # queued + running 总数；按设备数和吞吐调整
```

- 看 `state.json` 的 `max_pending` / `max_outstanding` 是否是预期值（`max_outstanding` 为生效值）；
- 看 `core.log` 是否有 `does not support constant_liar`；有则升级 Optuna 或接受该回退；
- 纯类别空间（如只有 `optimizer`、`scheduler` 两个枚举）本身组合有限，重复不一定是 bug；给搜索空间增加有意义的连续维度通常比继续调大上限更有效；
- 检查已完成 trial 的配置重复率（Optuna 的 SQLite schema 将参数存在 `trial_params` 表；把 `<STUDY_NAME>` 换成配置里的 `study.name`）：

```sql
WITH sig AS (
  SELECT trial_id, state,
         group_concat(param_name || '=' || param_value, '|') AS signature
  FROM (
    SELECT t.trial_id, t.state, p.param_name, p.param_value
    FROM trials t
    JOIN trial_params p ON p.trial_id = t.trial_id
    WHERE t.study_id = (
      SELECT study_id FROM studies WHERE study_name = '<STUDY_NAME>'
    )
    ORDER BY t.trial_id, p.param_name
  )
  GROUP BY trial_id, state
)
SELECT state,
       COUNT(*) AS trials,
       COUNT(DISTINCT signature) AS distinct_configs,
       ROUND(1.0 - 1.0 * COUNT(DISTINCT signature) / COUNT(*), 3) AS duplicate_rate
FROM sig
GROUP BY state;
```

`state='COMPLETE'` 的 `distinct_configs` 应接近 `trials`；如果 `COMPLETE` 重复率长期偏高，先降低 `max_outstanding`，再检查搜索空间是否有足够多的有效组合。`RUNNING` 行也会计入，这是正常的：在飞 trial 尚未完成。

### 2.28 `orchestrator.stop` 停止失败 / 残留 / 误杀风险

先跑只读预览：

```bash
python -m orchestrator.stop --config <CONFIG_PATH> --dry-run
python -m orchestrator.stop --root <EXPERIMENT_ROOT> --dry-run
```

它按以下顺序找核心：

1. `<root>/orchestrator/active_run.json`（权威来源，含 pid/pgid/starttime）；
2. 回退扫描 `/proc`（Linux）或 psutil 进程表（Windows/macOS）中 `python -m orchestrator.run`，并要求 argv 含配置绝对路径或实验根目录；
3. 若只找到 launcher，则从 launcher 的子进程和 `panels.json` 的 launcher 字段继续找核心。

排除：`bash -c '... orchestrator.run ...'` 包装 shell、`orchestrator.stop` 自身、stop 的全部祖先进程、其他实验根目录。

常见问题：

- **marker 指向的 PID 还活着但 starttime 不匹配**：说明 PID 已被复用。工具会拒绝 kill 并提示 `--force`；先确认 marker 确实是旧的（看 `state.json`/`core.log`），再在确认没有其他核心时用 `--force` 回退扫描。`--force` 只允许扫描，不会绕过身份校验去杀复用 PID。
- **说已停止但 GPU 仍忙**：检查 `state.json.running` 的 pid/pgid 是否还有对应进程，`active_run.json`/`panels.json` 是否残留，容器内 PID namespace 是否让宿主看不到进程；必要时在容器内执行 stop，或按 `state.json` 的命令人工确认。
- **核心退出后试次仍在**：工具会先快照核心后代，再按 `state.json` 的 `pid`/`pgid` 和进程树兜底清理；旧实验没有 `pgid` 时走进程树/命令行校验。若仍残留，检查权限、进程是否处于不可中断状态、是否被别的 supervisor 拉起。
- **`--keep-panels` 后面板消失**：确认 `panels.json` 和 `keep_panels` 是否存在，launcher 是否为新版本（旧 launcher 不认识 `keep_panels`）；可先用 `orchestrator.stop --root ... --keep-panels` 停止核心，再单独重启面板。面板是只读的，重启不影响实验数据。
- **`--via-file` 也不退出**：看 `core.log` 是否还在推进、`state.json.mode` 是否 `stopping`；核心卡在不可中断状态或严重 bug 时，只能按 §2.16 的方式终止进程树，并注意 active-run marker 残留。
- **Windows**：`SIGTERM` 在 Windows 上是强制终止而非 Python 信号；需要核心自己收尾时用 `--via-file`。此时 active-run marker 可能残留，下次启动用 `--force`（先确认没有核心在跑）。
- **退出码**：0 = 干净/已停止；1 = 参数或交互确认失败；2 = 仍有残留进程或 marker unsafe。脚本应先看 `--dry-run` 和退出码。

不要用 `pkill -f python`、`killall python` 或按脚本名全局匹配；同一机器可能有别人的实验。停止后若 `active_run.json` 残留，工具只提示，不自动删除，避免掩盖真实存活的核心。

### 2.29 `device_indices` 启动失败 / 选卡不符

`device_indices` 是 CUDA 便捷配置：启动时通过 NVML 把物理索引解析成 UUID 和总显存，只把这些设备交给调度器。

常见问题：

- **`devices and device_indices are mutually exclusive`**：两者只能留一个。需要手写 UUID/容量/名称时用 `devices`；只想写索引时用 `device_indices`。
- **`device_indices requires NVML/GPU availability`**：`monitor.enable_gpu` 为 false、驱动/NVML 不可用，或当前进程在看不到 GPU 的容器里。改成 `monitor.enable_gpu: true`、在能看到 GPU 的环境启动，或改用 `devices` 手写配置。
- **`device_indices contains unavailable GPU index(es)`**：索引越界或 NVML 可见卡数变化。先跑 `nvidia-smi -L` / `nvidia-smi --query-gpu=index,uuid --format=csv`，确认物理索引；容器里以容器内 NVML 视图为准。
- **任务看到了别的卡**：Runner 只注入选定卡的 `CUDA_VISIBLE_DEVICES=<UUID>`；任务内部不要再覆盖该 env，也不要用物理卡号。任务内应只看到一张卡（`cuda:0`）。
- **配置改了没生效**：配置只在 core 启动时读取；修改 `device_indices` 后重启 core。运行中的任务不会被迁移。
- **监控看到全部卡**：`resource_monitor/system.jsonl` 可能仍记录整机所有 NVML 卡（监控用途）；调度和 `state.json.system.devices` 只使用配置子集。
- **索引写错不会自动回退到全部卡**：启动直接报错，这是为了避免“以为只用了 4 张，实际用了全部”的事故。

### 2.30 pause 不生效 / 重启后仍暂停

- 检查文件路径：`<EXPERIMENT_ROOT>/orchestrator/pause`，不是 `runs/pause` 或配置目录。
- 看 `state.json` 的 `mode`/`paused`/`pause_file`；正常暂停时 `mode=paused`、`paused=true`、`stop_asking=false`。
- pause 只停止“ask 新 trial”和“启动队列任务”；运行中任务会继续跑完，这是预期行为。
- 如果同时存在 `drain`，drain 优先：会允许队列/运行中任务跑完，pause 不再阻止启动。要彻底暂停，先删除 drain。
- 如果同时存在 `stop`，stop 优先：会取消队列/运行中任务。
- pause 文件不会在 core 启动时自动删除；重启后仍暂停是预期行为，执行 `python -m orchestrator.pause --root <root> --resume` 或删除文件。
- `--resume` 只删除文件；如果 core 已经退出，需要重新启动 core 才会继续生成 trial。
- 暂停不是冻结进程；任务子进程仍在运行并占用资源。要停止它们用 `orchestrator.stop`。
- 如果暂停期间目标已经完成，实验会正常结束；这是计数语义，不是 pause 失效。

### 2.31 Study throughput 曲线为空 / 数值异常

- 先直接查接口：`GET /api/throughput?window_s=3600&max_points=600`。
- 只统计 `index.jsonl` 中 `status == "succeeded"` 的任务；失败/跳过/取消不算完成吞吐量，这是设计行为。
- 没有 succeeded 记录时 points 为空，图表显示 waiting；跑完第一个 trial 后才出现。
- 吞吐量是 **1 小时滚动窗口**：某点 = 窗口内完成数 / 实际窗口秒数 × 3600；首窗口按实际 elapsed 计算，不会按整小时低估。
- 曲线末端跟随 `state.json` 的 `ts`；长时间无新完成时会衰减到 0，属于正常现象。
- 面板进程要重启才能加载新的 `/api/throughput` 和前端 JS；只重启 core 不会更新已启动的旧面板进程。
- `state.json` 缺失或损坏时，曲线止于最后完成时间，不制造人工零尾巴。
- 前端操作：滚轮缩放、拖动平移、Shift+拖动框选、双击重置；hover 查看累计完成/窗口完成数/吞吐量。若鼠标操作无效，先硬刷新页面（浏览器缓存旧 JS）。
- `index.jsonl` 没有轮转/清理策略；如果手工删除/截断它，历史曲线也会丢失。

## 3. 什么时候停下来升级问题

- 需要在没有 GPU/昇腾的机器上验证硬件相关结论；
- 需要删除/覆盖正在使用的实验数据或 study DB；
- 发现密钥、凭据、个人信息；
- 多个实验共用同一 SQLite/study，可能出现写冲突；
- 需要发布/推送/对外暴露面板；
- 任务失败原因无法从 `core.log`、`index.jsonl`、任务 `stderr.log` 判断。

停下来时说明：卡在哪、已有证据、最小安全下一步。
