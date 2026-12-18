# 详细设计说明 v0.1

> 读者：维护者 ｜ 状态：当前 ｜ Owner: 项目维护者 ｜ 更新触发：设计、行为、默认值或未来方向变化
> 关联文档：[demand.md](./demand.md)（需求）、[design.md](./design.md)（结论）、[VERIFICATION.md](./VERIFICATION.md)（验证）。
> 本文说明每个模块“为什么这样设计”、讨论过但否定的方案及原因、以及未来演进方向。

## 1. 范围与设计原则

当前目标：单机、单卡任务、允许一卡多任务，先支持 NVIDIA + CPU，昇腾留接口；Windows 用 Git Bash + conda，Linux 用容器。未来多机、多卡任务、环节级编排不在本期实现。

设计原则：

1. **生成与执行解耦**：Optuna 只产任务；调度/执行侧不改超参数，只决定放置、等待、跳过。
2. **硬约束与软约束分开**：显存、host 内存不可压缩，必须硬准入；CPU、GPU SM 可压缩，允许超卖和互相影响。
3. **不预测时长**：时长不可可靠预测，调度只基于“当前空闲 + 将来可能空闲的容量”，不做 SJF/时长排序。
4. **每层返回结构化结果**：`TaskSpec → AdmissionDecision → TaskResult → ResourceSummary → ResourceEstimate`，调用者可据此做流程控制。
5. **可观测、可重启**：所有状态落文件/DB；面板是只读消费者，可随时关停重启。
6. **先简单可靠，再演进**：SQLite、规则预测器、psutil 看门狗优先；复杂方案留口子不提前实现。

## 2. 运行模型与代码边界

```
TaskSource (Optuna) ──ask/tell──> Dispatcher ──spawn──> Runner ──> task (sh/python)
                                      │  ▲                    │
                                      │  └── Predictor <── Monitor
                                      └── FIFO queue + 队首预留
```

- **Dispatcher**：单进程，持有队列、运行中任务、设备状态、计数；负责准入、放置、看门狗决策、状态快照。
- **Runner**：每个任务一个 supervisor 线程/子进程，负责 env、进程树、超时、结果收集；不做调度决策。
- **Monitor**：Service 模块；Runner 内的 TaskMonitor 采单任务进程树；Dispatcher 内的 SystemMonitor 采整机。
- **Predictor**：消费历史 summary，输出资源需求分位数 + 置信度；不直接决定是否放。
- **TaskSource**：Optuna 适配器，`ask()` 产 `TaskSpec`，`tell()` 回状态。
- **Launcher**：可选的一键启动器，只是父进程，不进入核心链路。

代码边界：核心模块不 import 面板/launcher；Optuna、pynvml、FastAPI 都是延迟导入的可选依赖，CPU-only 也能跑。

## 3. 任务模型与 Runner 契约

### 3.1 TaskSpec

- `command: list[str]`：直接 argv，sh 或 python 一视同仁；不做进程内函数调用。
- `workdir`：task_dir（`.orchestrator/`）；配置、result、监控、日志都放里面。
- `experiment_dir`：任务实验文件夹（`tasks/trial-XXXXXX/`）；bash 的业务产物只写这里。
- `cwd`：可选，子进程实际执行目录（Popen cwd）。省略时用 `base_dir`；相对值按 `base_dir` 解析。
- `base_dir`：配置级相对路径基准；null = 配置文件目录；相对 = 配置文件目录；绝对原样。
- `cwd` 只是 `Popen(cwd=...)`；复制脚本会改变 `$0`（argv[0]），Runner 不修复、也不感知脚本同级资源；需要调用者自己处理。
- 兼容旧写法：`command=["bash", "-lc", "cd <dir> && bash <script> ..."]`；保留作参考，新代码优先用 `cwd`。
- `config`：超参数字典（adapter 已写一份到 `workdir`）。
- `env`：任务额外环境变量；Runner 会注入 `ORCH_EXPERIMENT_DIR`、`ORCH_WORKDIR`、`ORCH_RESULT_PATH`、`ORCH_CWD`。
- `result_path`：约定 `workdir/result.json`（即 `<experiment_dir>/.orchestrator/result.json`）。
- `trial_id`、`family`：元数据；当前单族。
- `timeout_s`：可选，超时由 Runner 杀树。

### 3.2 设备可见性

Runner 在子进程 env 里**只设置一次**：

- NVIDIA：`CUDA_VISIBLE_DEVICES=<uuid>`；
- 昇腾：`ASCEND_RT_VISIBLE_DEVICES=<index>`；
- 任务内部永远用 `cuda:0` / `npu:0` 相对索引，不再改 env。

原因：CUDA 可见性在初始化后不可变；不同库读 env 时机不同；嵌套覆盖会出现看不到卡/用错卡。用 UUID 而不是索引，避免容器重映射后错位。

### 3.3 结果契约

任务写 `result.json`：

```json
{"status": "ok", "objectives": [0.87], "error_type": null, "error_message": null}
```

- 退出码 0 且文件存在 = 成功；退出码非 0 = 失败；文件缺失 = 失败。
- objectives 支持单值或多目标列表。
- 结果文件比解析 stdout 稳；stdout/stderr 只做日志。
- Runner 额外识别 `CUDA out of memory` / `OutOfMemoryError` 等文本，标记 `vram_oom`。

### 3.4 为什么是子进程

- 设备 env 隔离、进程树归因、超时 kill、崩溃隔离都依赖独立进程。
- 进程内调用会污染调度器地址空间，CUDA 初始化后无法换卡，任务崩溃可能带走调度器。
- sh 和 python 都是子进程，只是 argv 不同；切换语言不改 Runner。

## 4. 调度器

### 4.1 FIFO + 队首预留不变量

任务按生成顺序排队；只有队首 H 有“预留权”。不绑定具体卡，因为不预测时长，无法知道哪张卡先空出来。

每个任务启动前把**预测峰值**加入 `ResourceLedger`，任务结束/失败/超时/OOM/取消/启动失败后统一释放。reservation 在整个任务生命周期持有；当前实际用量低不会释放预约。若实测峰值超过预约，只上调预约并阻止新任务。

容量与预约（每张卡 d）：

- `H_cap = H_total - host_mem.reserve`
- `V_cap(d) = T(d) - scheduler.vram_reserve_mib`
- `H_reserved = Σ running.host_reserved`
- `V_reserved(d) = Σ running.vram_reserved(d)`
- 候选任务还必须满足：
  - `H_reserved + new.host <= H_cap`
  - `V_reserved(d) + new.vram <= V_cap(d)`

实际安全检查和 reservation 检查同时保留：当前 `available`/`U_actual` 防止立即爆，reservation 防止运行任务未来峰值把容量吃掉。

并发上限：

- `scheduler.max_running`：全局同时在跑的任务数上限；
- `scheduler.max_running_per_device`：每卡同时在跑的任务数上限；
- 两者都是 `null` 表示不限；只影响新启动，不驱逐已运行任务；
- 冷启动、ramp、normal 和 backfill 共用同一组上限；
- 达到上限时任务继续排队，任务结束后释放运行槽位。

定义（每张卡 d）：

- `T(d)`：卡总显存；
- `U_actual(d)`：NVML 当前已用（含外部进程）；
- `U_est(d)`：我们运行中任务的预测显存之和；
- `E(d) = max(0, U_actual(d) - U_est(d))`：外部占用估计；
- `F_now(d) = T(d) - max(U_actual(d), U_est(d))`：当前可放；
- `B(d)`：队首等待期间新放上去的回填任务显存之和；
- `F_future(d) = T(d) - E(d) - B(d)`：当前运行任务都结束后，队首可用容量。

host 内存：

- `H_avail`：当前 available；
- `H_running`：运行中任务预测 host 内存之和；
- `R = max(5 GiB, 5% × H_total)`：空闲余量（free floor，不是单任务上限）；
- `B_host`：回填任务 host 内存之和。

规则：

1. 队首 H：
   - 若存在 d 使 `F_now(d) ≥ d_H.vram` 且 `H_avail - d_H.host ≥ R` → 立即放；
   - 否则等待；要求存在 d 使 `F_future(d) ≥ d_H.vram`，且 `H_avail + H_running - R - B_host ≥ d_H.host`。
2. 后续任务 T 回填：
   - 先检查 T 当前放得下；
   - 再模拟放置后队首不变量是否仍成立；
   - 成立才放，并把 T 的需求计入 `B(d)`/`B_host`；
   - 不成立就不放 T（T 留在队列，不丢弃）。
3. 队首被放行或跳过时，重置 `B`/`B_host`（新队首把当前运行任务视为“会结束的旧任务”）。
4. `d_H.vram > max T(d)` 或 `d_H.host > H_total - R` → `never_fits`，跳过。
5. 正常任务还必须通过 `ResourceLedger` 的 host/vram 预约总量检查；当前实际检查和预约检查同时满足才启动。

例子：卡 24 GiB，外部 2 GiB，运行中预测 10 GiB → `F_now=12`；队首需 16 GiB，现在放不下，但 `F_future=22 ≥ 16`，等待。回填 5 GiB 后 `F_future=17`，仍可；再回填 3 GiB 则 `F_future=14 < 16`，拒绝。当前任务结束后队首即可放。

为什么这样：

- 避免“放不下就丢”导致大任务被小任务无限插队；
- 不需要预测时长，也不绑定具体卡；
- 其他卡仍可回填，保留吞吐；
- host 内存是全局资源，必须和显存一起进不变量。

候选卡集合本身由 `devices` / `device_indices` 决定：`null` 自动检测全部；`device_indices: [0,1,2,5]` 在 core 启动时通过 NVML 解析物理索引为 UUID 和总显存，只把这些 DeviceInfo 交给 AdmissionController；`devices` 是手写 UUID/容量/名称的完整形式，两者互斥。显式选择时索引越界、重复或 NVML 不可用会启动失败，不静默回退到全部卡。使用 UUID 而不是裸索引，是为了让 `CUDA_VISIBLE_DEVICES`、NVML 实时 used 查询和 admission 的 device_id 匹配使用同一个稳定标识。

选卡策略（`scheduler.placement_policy`）只作用于“已经通过准入的卡”：

- `least_loaded`（默认）：按 `F_now(d)` 选最大剩余显存；`F_now` 以实测 used 为下限并预留运行中任务估计，避免估算偏小或 unknown 时持续挤满一张卡；
- `best_fit`：选最小可放剩余显存，适合紧打包；
- `first_fit`：device index 最小的可放卡；
- `round_robin`：设备轮转；
- `by_utilization`：选 NVML 利用率最低；没有利用率数据时回退 `least_loaded`；
- 除 round-robin 外，tie-break 统一按 device index 升序；`can_place_now` 的余量判断不变。
- 旧版本的紧打包行为对应 `best_fit`；升级后需要保留旧行为时显式配置 `scheduler.placement_policy: best_fit`。

### 4.2 一卡多任务

- 硬约束：每卡显存（含每个进程的 CUDA context 开销）、全局 host 内存。
- 软约束：CPU、GPU SM；允许超卖，监控实际 slowdown；默认不阻止。
- 准入用预测 p95/max + 安全系数；实际 NVML 已用也纳入 `max()`，防止预测偏低。
- 带宽（PCIe/NVLink/HBM）只观测，不参与准入：per-process 归因不可靠。
- 可选 `max_tasks_per_gpu` 作为运营旋钮，不作为核心算法依赖。

### 4.3 冷启动

- 阶段 A：每卡同时 1 个任务，卡间并行；K=3 个“尝试”/卡（成功失败都算），总量 `K × 卡数`。
- 纯随机采样，不显式塞极值配置。
- 所有任务都运行，唯一例外是 host 内存硬保护：启动前 `H_avail ≥ R`，运行中看门狗仍生效。
- 冷启动任务照常创建 reservation；`force=True` 只绕过预约容量检查，不绕过实际 host 安全线和一卡一任务约束。reservation 标记 `forced/overcommitted`，任务结束后正常释放。
- 冷启动阶段不启用普通多任务装箱；全部冷启动任务结束后再进入 reservation 调度。
- 冷启动同样受 `max_running` / `max_running_per_device` 限制；必要时减少同时测量的卡数。
- 阶段 A 的预算用完后，等待已启动的冷启动任务全部结束，再进入阶段 B（预测准入）。
- 失败记录原因：`vram_oom`、`host_oom_guard`、`timeout`、`nonzero_exit`、`invalid_config`。
- 当前单族，K 按卡计；未来多族再讨论按族覆盖。

为什么 K=3：

- 16/卡会产生 100+ 个冷启动 trial，时间长且占用预算；
- 3/卡足够给预测器一个初始种子，之后靠在线失败样本继续学；
- 代价是宽搜索空间的极端大占用覆盖有限，阶段 B 初期用保守上界。

### 4.4 目标计数与停止

Dispatcher 自己维护 `asked / queued / running / completed / failed / skipped`，**不直接用 Optuna 的 RUNNING**：`study.ask()` 一调用 trial 就是 RUNNING，排队中的 trial 会污染计数。

目标模式（最多一个非 null）：

- `target_trials`：整个 study 的累计目标；启动时从 storage 取 baseline（`completed_running` 用 COMPLETE 数，`asked` 用总 trial 数）。
- `increment_trials`：本次 dispatcher 的增量目标。
- 两个都 null：无上限；启动打 warning，提示 `Ctrl+C` 一次或写 `<root>/orchestrator/stop` 手动结束。

统计策略 `count_mode` 与目标模式正交：

- `completed_running`：只数 COMPLETE + 实际 running；跳过/失败不计。
- `asked`：asked/总 trial 数，包含跳过/失败。

另有 `max_asked` 安全阀，防止大量不可行配置导致 study 不收敛。

停止文件分两种：

- `orchestrator/stop`：强制停止，取消队列/运行中任务，产生 `cancelled`；
- `orchestrator/drain`：只设置 `stop_asking=True`，停止生成新 trial；队列和 running 继续，全部结束后 `_is_done()` 返回 true，`_shutdown()` 无任务可取消；
- core 启动时清理残留 `stop`/`drain`；`stop` 优先于 `drain`；两种 source（optuna/grid）共用 `_maybe_ask`。

已知简化：停止时在飞/排队任务可能让最终完成数略少或略多；不做补偿重试。`max_pending` 只限制队列深度；`max_outstanding` 限制 queued + running，null 时回退 `max_pending`，避免大量 RUNNING 空挂。

TPE 并发采样：`TPESampler(constant_liar=True)` 让 RUNNING trial 以虚拟目标参与建模；纯类别空间仍建议增加有意义的连续维度。旧版 Optuna 不支持该参数时记录 warning，并依赖 `max_outstanding` 限制未完成 trial。

续跑：加载已有 study；获得 active-run 租约后把旧 RUNNING 标 FAIL；队列/在飞任务不恢复。

### 4.5 启动节流

- 配置 `min_start_interval_s`：两次任务启动之间的**全局**最小间隔，0 = 关闭（默认）。
- 作用点：冷启动、队首、回填的每次 `_start_task` 之前；`state.json` 的 `scheduler.last_start_ts` / `next_start_ts` / `start_gate_blocked` 可观察。
- 目的：错开启动高峰（数据加载、CUDA context、host 内存尖峰），避免同时启动把资源打到瞬时上限。
- 代价：吞吐下降；冷启动阶段会被拉长。默认 0，不改变现有行为。
- 当前是全局间隔，不区分设备；未来如需“每卡独立间隔”再扩展。
- 否定方案：把 delay 写进任务内部（不影响调度器，无法控制真实启动节奏）；用 `monitor.interval_s` 代替（它只是采样间隔）。

### 4.6 失败处理

- 失败/跳过都写 `TaskResult`，记录 `error_type`、退出码、日志路径、资源轨迹。
- Predictor 把失败当删失样本（需求 ≥ 实际/估计），Optuna 目标不收录失败值。
- Runner 清理残留进程树；显存 OOM 失败局部化；host OOM 由看门狗提前拦截。
- 暂不把失败反馈给生成器；避免污染目标。后续可选显式可行性约束。

### 4.7 网格模式（source.kind=grid）

- 目标：有限组合 × replicates 完整尝试；不需要 TPE。
- 组合来自适配模块的 `grid() -> list[dict]`；参数必须是 scalar/hashable。
- 每个 `(组合, replicate)` 用 `optuna.trial.create_trial` + `study.add_trial` 写入固定参数 trial（user_attrs: `phase=grid/replicate/grid_key`），不经过 sampler。
- 覆盖：COMPLETE/FAIL/PRUNED 都算已覆盖；`skipped_never_fits` 记 PRUNED，不强行启动。
- 续跑：扫描同一 study 的 grid trials，终态跳过；RUNNING 由 active-run 租约接管后标 FAIL。
- 调度：默认 `ramp_one_per_device` 先每卡 1 个任务，然后交回正常准入/一卡多任务；若 `cold_start.enabled=true` 且 `per_device>0`，冷启动优先于 ramp，先做 K 轮串行冷启动，结束后再按预测装箱。网格冷启动仍对 `never_fits` 的格子记 PRUNED/已覆盖，不强行启动。
- 结束：source 枚举完返回 None；`target_mode=source`；target/increment 留空。
- 监控、任务目录、资源面板不变；旧 optuna 模式不受影响。
- 限制：grid 参数不能是 list/dict；条件参数用显式组合列表表达。

### 4.8 任意终端停止（orchestrator.stop）

背景：用户通过 SSH 启动后断开终端，核心和试次仍在后台；手工 `ps`/`pkill` 容易误杀同机别人的实验。`run.py` 已把 SIGINT/SIGTERM 接到同一个优雅停止处理器，缺的是不依赖原终端的入口。

- 锚点：`--config <yaml>` 或 `--root <experiment_root>`；两者都给时 root 优先。配置的 `experiment_root` 相对配置文件目录解析，与 run/launch 一致。
- 发现优先级：`orchestrator/active_run.json`（权威 pid/pgid/starttime）→ `/proc`/psutil 扫描 `python -m orchestrator.run`，且 argv 含配置绝对路径或实验根目录 → launcher 子进程/`panels.json` launcher。排除 `bash -c` 包装、`orchestrator.stop` 自身及其全部祖先、其他实验根目录。
- PID 复用：marker/state 记录 `/proc/<pid>/stat` 第 22 字段 starttime（Linux）或 psutil create_time（Windows）。kill 前重新校验；不匹配时拒绝并提示 `--force`，`--force` 只允许回退扫描，不绕过校验。
- 停止顺序：快照核心后代 → SIGTERM 核心（等价 Ctrl+C）→ 等 `--wait` → SIGKILL → 核心退出后清理剩余试次 → 面板（除非 `--keep-panels`）。核心优先，避免试次被杀后被调度器重拉。
- 试次归属：Runner 每个试次 `start_new_session=True`（已有），`state.json` 的 running 记录增加 `pid/pgid/pid_starttime/pid_create_time`；停止时 `killpg(pgid)`，旧实验无 pgid 时回退进程树。**不使用项目侧参数名/命令行字符串匹配**：`--output_root_path`、`ORCH_EXPERIMENT_DIR` 等都是项目约定，改名即失效；进程组/进程树由内核维护。
- 面板：launcher 把 panel pid/starttime 写入 `orchestrator/panels.json`；`--keep-panels` 写临时 `keep_panels` 标记，launcher 在 finally 中消费并跳过面板终止。面板是只读的，可独立重启。
- `--via-file`：写 `orchestrator/stop` 作为首触发；用于信号被屏蔽、容器/Windows 需要核心自己收尾的场景。超时仍升级 SIGKILL。
- Windows：没有进程组；`SIGTERM` 是强制终止而非 Python 信号。进程树用 psutil，优雅停止优先 `--via-file`，文档明确标注差异。
- 停止产物：被中断试次的 `result.json`/日志/中间文件可能残缺，不能作为有效结果；grid 的 FAIL/PRUNED/CANCELLED 都算已覆盖，重试需换新的 study.name + storage + experiment_root。
- 幂等：无进程时返回 0 并提示已停止；`active_run.json` 残留只提示，不自动删除，避免掩盖真实存活的核心。
- `--detach`/PID 文件仍不做；stop CLI 不依赖 launcher 是否存活。

### 4.9 暂停与继续（pause）

- 语义：只暂停“生成新 trial”和“启动队列任务”，不终止运行中任务；适合“先别开新任务，等我想好再继续”。
- 信号：`<experiment_root>/orchestrator/pause` 文件；CLI `python -m orchestrator.pause [--config|--root] [--resume|--status]`。
- Dispatcher 在 `_maybe_ask` 和 `_schedule` 检查 pause；`_start_task` 再做一次防御，避免单次调度循环中继续启动。运行中任务的 result/monitor/watchdog 流程不变。
- 状态：`mode=paused`、`paused=true`、`pause_file`；`stop_asking` 必须保持 false，否则 `_is_done()` 会在队列/运行清空时提前结束。
- 恢复：删除文件；下一次循环恢复 ask 和调度。已完成 trial 不重跑，队列中未开始的任务继续。
- 优先级 `stop > drain > pause`：drain 的目的是让已有队列/运行任务跑完，因此 drain 存在时 `_pause_requested()` 返回 false；stop 直接取消。
- 不自动删除 pause：它是状态而不是一次性信号；重启 core 后仍暂停，需要显式 resume。
- 不做 SIGSTOP/SIGCONT 冻结：会停掉 heartbeat/monitor/watchdog，且任务子进程仍在跑，语义不完整；暂不实现。
- 不做任务级 checkpoint：暂停只影响调度，重启后的“继续”仍是 study 级，不是任务现场恢复。
- 暂停期间不推进目标收尾：`_maybe_ask` 在 pause 检查处返回，目标达成要等 resume 后由下一轮循环判断；避免在队列被 pause 冻结时出现“目标已达成但队列永远不启动”的僵局。

## 5. Predictor

- 历史按 `family + config_hash` 索引；记录成功/失败、观测峰值、删失下界、估计值、时长。
- `host_known` / `vram_known` 标记该维度是否有真实测量；未知字段不进入 exact/family p95。
- 估计优先级：
  1. 同配置的成功测量样本 → p95；
  2. 同族的成功测量样本 → p95；
  3. 没有测量样本 → 默认值（host 1 GiB，vram 1 GiB，可配置），并标低置信度。
- 失败样本：`vram_oom` / `host_oom_guard` 只保留观测下界；没有观测时用稳定默认值，不把 estimate 写回 demand，也不递归乘 safety。
- `safety_factor` 只在最终输出估计时应用一次；不参与历史记录生成。
- 任务显存/主机内存无法归因时：`vram_known=false` / `host_known=false`，不写 0，也不把 estimate 伪装成实测。
- 旧 schema 记录（没有 known/source 字段）视为未测量；旧 0 记录不会进入精确历史。
- 输出 `ResourceDemand + confidence + source`；可行性由调度器结合 reservation 和设备状态判断。
- 不预测时长；时长只记录统计。
- 为什么先不用 ML：冷启动数据少，分位数/规则更稳、可解释；几百条样本后可上 LightGBM/kNN，输入配置特征 + 外部负载。

## 6. Monitor

### 6.1 分层

- **TaskMonitor**（Runner 内）：采自己的进程树，写任务目录；任务结束写 summary。
- **SystemMonitor**（Dispatcher 内）：采 host CPU/内存、每卡 total/used/util，写实验根目录；提供最新快照给调度器。
- 同一个 Monitor 模块，两种用法；不另起第二套全局 per-task monitor。
- 任务级 VRAM 归因顺序：
  1. **启动前 PID probe**（`run.py`，在 source/Dispatcher 之前）：选择空闲 CUDA 卡，启动 2~3 个短生命周期 probe；probe 显式初始化 CUDA、分配显存、持有 `hold_s`，编排器轮询 NVML process list，检查 probe 进程树 PID 是否出现且 `used > 0`；
  2. probe 成功次数达到 `required_matches` 且所有成功 probe 都匹配 → 全局 `vram_attribution.mode=pid`；
  3. TaskMonitor 每个采样点始终计算 `pid_vram_bytes = sum(NVML used for task tree pids)`，即使模式未确认也保留候选；
  4. PID 模式且本任务有匹配 PID、值 > 0 → `source=pid`；否则回退 self-report / device-delta / unknown；
  5. 整卡 device-delta 仍保留：Runner 在 Popen 前读取目标卡 used 作为 baseline，仅当该卡 NVML GPU 进程数恰好为 1 时采信；
  6. 任务可选写 `<workdir>/resource_monitor/self_report.json` 的 `{"peak_vram": bytes}`；PID 不可用时优先于 device-delta。
- 不再做 in-band 全任务 PID/NVML PID 集合发现。probe 未确认时直接走回退链，避免等待第一波任务；任务运行期只做一次本地检查“本任务进程树是否有 PID 出现在 NVML”，防止 probe 成功后任务处于不同 namespace。
- probe 依赖能 import torch 且初始化 CUDA 的 Python；通过 `monitor.pid_probe.python` 指定。probe 启动失败/环境不可用只记 inconclusive，不阻塞实验。
- 没有测量值时，predictor 使用稳定默认/family 回退，并标 `host_known=false`/`vram_known=false`；不会把 unknown 当成 0，也不会把回退值写回实测历史。

### 6.2 数据布局

```
<task_dir = <experiment_root>/tasks/<task_id>/.orchestrator>/
    config.json
    result.json
    logs/
    resource_monitor/
        meta.json
        samples.jsonl       # vram_bytes 可为 null；pid_vram_bytes 是候选值
        summary.json        # vram_bytes.peak 可为 null；source=pid/self_report/nvml_delta/unknown
        self_report.json    # 可选，任务自报峰值

<experiment_root>/resource_monitor/
    system.jsonl
    index.jsonl

<experiment_root>/orchestrator/
    state.json
    decisions.jsonl
    active_run.json
```

- `meta.json`：task/trial id、family、config hash、device uuid、start/end、status、error_type。
- `samples.jsonl`：1s 采样；进程树 PSS/RSS/CPU、本任务显存（`vram_bytes=null` 表示无法归因）；`pid_vram_bytes` 始终记录 per-PID 候选。
- `summary.json`：peak/mean/p95/p99、样本数、时长；`vram_bytes` 含 `source`、`known_samples`、`unknown_samples`，peak 可为 null；`pid_vram_bytes` 是候选统计。
- `self_report.json`：可选任务契约；`peak_vram` 为字节数，PID 不可用时优先于 NVML delta。
- `system.jsonl`：host、每卡 total/used/util；外部占用由调度器结合运行任务估算。
- `index.jsonl`：一任务一行，dispatcher 单写者。
- `state.json`：队列、运行中、计数、设备、host、看门狗、冷启动剩余、`scheduler.vram_attribution`（probe 模式/命中数）、`scheduler.reservations`（host/vram 预约明细、forced/overcommitted）；原子写（temp + replace）。

### 6.3 开销与精度

- 1s 采样；pynvml + psutil 常驻，不起 `nvidia-smi` 子进程；批量 flush。
- host 内存优先 PSS 对进程树求和；PSS 不可用回退 RSS 并记录 `host_source=rss`。RSS 会重复计算共享页，admission 默认用 PSS；有独立 cgroup 时可直接用 cgroup peak。
- 外部显存：`max(0, NVML used - 我们运行任务估计)`；host 直接看 available。
- 任务显存 delta 依赖“该卡仅一个 GPU 进程”；同卡多任务并行时由任务自报峰值补足，否则 unknown。
- GPU 利用率/带宽通常只有设备级，per-process 归因只做近似观测。

### 6.4 host 内存看门狗

- `R = max(5 GiB, 5% × H_total)`；软阈值 `R`，硬阈值 `R/2`。
- 准入：`H_avail - 预测峰值 ≥ R`。
- 运行期：连续多次采样低于软阈值停止接新任务；连续多次低于硬阈值，杀占用最大/增长最快的任务，标记 `host_oom_guard`。
- 目的：避免宿主 OOM killer/系统卡死；显存 OOM 不触发此逻辑。
- 后续可选 Linux cgroup / Windows Job Object 做硬隔离；P0 用 psutil 看门狗。

## 7. Optuna 集成

- 一个 study = 一个目标 + 一个参数空间 = 当前一个流水线族。
- 单 Dispatcher 用 `study.ask()` / `study.tell()`；Runner 子进程是并行单位；不再用多个 Optuna worker。
- 状态映射：成功 → `COMPLETE`；跳过/取消 → `PRUNED`；失败 → `FAIL`。
- 目标模式：`target_trials`（study 累计）/ `increment_trials`（本次增量）最多一个非 null；两个 null = 无上限。
- Active-run：启动前 acquire `<experiment_root>/orchestrator/active_run.json` 租约；发现活跃 dispatcher 直接报错退出；stale 接管后把旧 RUNNING 标 FAIL；PID 活着但心跳过期默认拒绝，`--force` 才接管。
- 配置文件由适配器写 `workdir/config.{json|yaml}`（`source.config_format`，默认 json），再调用 `build_task`；任务入口只拿路径。
- `trial.set_user_attr("queue_state", ...)` 标注 `asked/queued/running`，弥补 Dashboard 把排队也显示成 RUNNING 的问题。
- SQLite：WAL + `busy_timeout`；单写者；监控数据独立文件。
- 失败不反馈生成器；`max_asked` 防死循环。
- 为什么不用多 worker `study.optimize`：每个 worker 各自判断目标数会超发；`study.stop()` 只停本进程；SQLite 多写者锁竞争；队列/准入在生成侧不可见。

## 8. 存储

- Optuna：SQLite（单 dispatcher 单写者）；WAL 允许 Dashboard 并发读。
- 布局：`<experiment_root>/{optuna.db,state.json,system.jsonl,index.jsonl,logs/,tasks/trial-XXXXXX/.orchestrator/}`。
- 监控：JSONL/JSON 文件；任务数据跟任务目录走；汇总靠 index + 扫描任务目录。
- 分析：需要时离线导入 DuckDB/Parquet；不在线多进程写 DuckDB。
- 未来多 dispatcher/多机：PostgreSQL/MySQL。

## 9. 可视化

- 可选、独立进程，不进入核心链路。
- 资源面板：自定义代码放 `orchestrator/dashboard/resource/`；FastAPI + 静态 HTML/JS + 原生 canvas（不依赖外网 CDN）；2s 轮询；总览/任务/历史。
- Study throughput：`/api/throughput` 从 `index.jsonl` 的 `status=="succeeded"` 和 `ended_at` 派生；累计完成阶梯线 + 1h 滚动吞吐量（trials/hour），x 轴墙钟时间；首窗口按实际 elapsed 计算，state 缺失时止于最后完成时间，不制造零尾巴。前端支持滚轮缩放、拖动平移、Shift+拖动框选、双击重置和 hover；服务端按 index mtime/size 缓存解析结果。
- HPO 面板：官方 `optuna-dashboard`，读同一 SQLite；支持 RUNNING trial 近实时刷新；不自研。
- 生命周期：只读；随时关/重启；实验结束后指向历史根目录/DB 仍可看。
- 部署：端口可配置，绑定 `0.0.0.0`，研发局域网，无鉴权/反代。
- 为什么 FastAPI 而不是 Streamlit：长期服务、多访问者、只读 API 更稳；Streamlit 适合快速原型但会话模型不适合常驻服务。
- 为什么不用 dispatcher 直接托管 UI：面板崩溃/重启不应影响调度，生命周期解耦。

## 10. 启动与生命周期

- 核心：`python -m orchestrator.run --config <exp>`；启动时先 acquire active-run 租约，再创建/加载 study；Dispatcher 内部起 SystemMonitor、Runner 子进程。
- 活跃检测：另一个 dispatcher 正在写同一 study root 时直接报错退出；stale 租约接管；`--force` 用于 PID 活着但心跳过期的场景。
- 单服务：资源面板、HPO 面板各自命令，可独立启动。
- 一键启动器：`python -m orchestrator.launch --config <exp>`；顺序 core → 就绪 → 面板；前台 supervisor；Ctrl+C 先停面板再停 core；core 退出则停面板；面板失败只告警；日志写 `<root>/logs/`。
- launcher 启动成功后打印控制提示：stop（config/root、`--dry-run`、`--keep-panels`）和 pause（暂停/status/resume）；`--help` epilog 同样列出。launcher 被 SSH 断开或强杀时，core/面板因独立 session 仍可存活，可用 `orchestrator.stop` 定位。
- `--no-panels` / `--only-panels` 拆分；`--detach` + PID 文件后续可选。
- 为什么 launcher 不放进 core：保持可选、解耦；core 不被面板拖死。
- 生命周期入口：`orchestrator.stop` 不依赖 launcher，直接停 core/trials/panels；`--keep-panels` 通过 `keep_panels` 标记让 launcher 跳过面板终止。

## 11. 跨平台

- Windows：Git Bash + conda；Python 跨平台；进程树用 psutil，不依赖 Git Bash `kill`；路径用 pathlib/as_posix；不做昇腾。
- Linux 容器：psutil + cgroup（后续）；NVIDIA/昇腾。
- 设备可见性 env 由 Runner 设置一次；容器内以容器视角为准，不映射回宿主。
- 不做两套平台实现；shell 脚本仍可由 Git Bash 调起。

## 12. 已讨论并否定的方案

| 方案 | 为什么否定 |
|---|---|
| 放不下就丢（严格 skip） | 大任务被小任务无限插队，饥饿 |
| 全局串行等大任务 | 其他卡空闲，吞吐差 |
| SJF/预测时长排序 | 时长不可可靠预测；用户明确不预测 |
| 抢占运行中任务 | pipeline 状态丢失、复杂度高、当前不需要 |
| 绑定队首到某张卡 | 不知道哪张卡先空；不变量更简单 |
| K=16/卡冷启动 | 100+ trial，时间长；K=3 先种子 |
| 冷启动塞极值配置 | 用户选择纯随机；靠阶段 B 保守上界 |
| 多 Optuna worker 各自 optimize | 目标数超发、stop 只停本进程、SQLite 锁竞争 |
| 失败/跳过写入目标值 | 污染目标；容易让 HPO 学错 |
| 现在上 constrained HPO | 复杂度高；先记录，后续可选 |
| 进程内调用 Python 任务 | 设备 env/进程树/崩溃隔离都丢 |
| 给 sh 再包一层 Python wrapper | 不必要；直接 argv 子进程 |
| 每个任务立即 cgroup/Job Object | P0 复杂；先 psutil 看门狗 |
| 监控数据写 Optuna SQLite | 锁竞争；监控高频写 |
| 另起第二个全局 per-task monitor | 重复采样；一个模块两种用法够了 |
| 多进程并发写 DuckDB | DuckDB 单写者；文件更简单 |
| 现在上 PostgreSQL | 单 dispatcher + SQLite 足够 |
| 统一一个大 Dashboard | 资源/HPO 生命周期不同；分开更稳 |
| Streamlit 作为常驻服务 | 会话模型、多访问者不如 FastAPI 稳 |
| Core 自己拉起面板 | 生命周期耦合；launcher 单独做 |
| 现在做反代/鉴权 | 研发局域网，无此需求 |
| Windows 单独一套实现 | Python 跨平台 + Git Bash 足够 |

## 13. 未来演进

1. **多机**：Dispatcher + 每节点 agent；TaskSpec/TaskResult 可序列化；共享存储或对象存储；暂不引入消息队列。
2. **多卡任务**：TaskSpec 增加 `cards` 需求；调度器做多卡放置；当前单卡假设要改。
3. **环节级编排**：把 pipeline 拆成 stage 单独调度；现有 TaskMonitor 的子树数据可做 stage 归因；改动大，后续。
4. **硬资源隔离**：Linux cgroup v2 / Windows Job Object，替代部分看门狗逻辑。
5. **GPU 共享增强**：MPS/MIG、显存配额；当前只做准入。
6. **预测器增强**：LightGBM/kNN、配置特征、外部负载特征；数据足够后替换分位数基线。
7. **可行性反馈**：把 skip/fail 原因作为 constrained HPO 的约束（Optuna `constraints_func` 或自定义 sampler），先不污染目标。
8. **重试策略**：失败任务“单独占卡重试一次”；当前未定。
9. **面板增强**：告警、历史对比、认证（如未来离开局域网）。
10. **Launcher `--detach`**：后台运行 + PID 文件；`orchestrator.stop` 已实现，不依赖 detach。
11. **多流水线族**：多 study / 多 source；K 按族分配。

## 14. 待定问题

- 看门狗阈值在目标机器上的校准（5 GiB/5% 是默认）。
- 失败任务是否自动单独占卡重试一次。
- 采样间隔、原始数据保留/降采样策略。
- SystemMonitor 放 Dispatcher 线程还是独立进程。
- 冷启动预算用完后是“等运行中的冷启动任务全部结束”还是立即切阶段 B（当前设计为前者）。
- Predictor 默认值（host 1 GiB / vram 1 GiB）保持当前配置；冷启动/部署方负责校准，不在代码里自动抬高。

## 15. 当前实现状态

已实现并测试：

- `orchestrator/scheduler`：FIFO + 队首预留不变量、reservation ledger、回填、冷启动、目标计数、失败/跳过。
- `orchestrator/runner`：子进程、单次设备 env、进程树清理、超时、result.json、host 看门狗接口。
- `orchestrator/monitor`：PSS/RSS 进程树采样、PID 探针、NVML（可选）、SystemMonitor、JSONL/summary/index/state。
- `orchestrator/predictor`：配置/族历史、分位数、host/vram measured 标记、失败删失下界。
- `orchestrator/sources/optuna_source.py`：单 dispatcher ask/tell、SQLite WAL、trial user attrs、累计 baseline、旧 RUNNING 标 FAIL。
- `orchestrator/sources/grid_source.py`：固定网格 × replicates、study 记录、续跑覆盖检测、ramp/可选冷启动调度。
- `orchestrator/active_run.py`：active-run 心跳租约；活跃检测、stale 接管、`--force`；marker 记录 pid/pgid/pid_starttime/pid_create_time。
- `orchestrator/processes.py`：跨平台进程表、/proc starttime、进程组/后代、Python `-m` 命令匹配。
- `orchestrator/stop.py`：任意终端停止 CLI；marker 优先 + 回退扫描、PID 复用校验、自保护、核心优先、试次进程组、面板 marker/keep。
- `orchestrator/pause.py`：pause 文件/CLI；暂停生成和队列启动，运行中继续；`--resume`/`--status`。
- `Dispatcher`：pause 检查接入 `_maybe_ask`、`_schedule`、`_start_task`；`state.json` 增加 `paused`/`pause_file` 和 `mode=paused`。
- `orchestrator/dashboard/resource`：只读资源面板，2s 轮询；`throughput.py` 从 `index.jsonl` 派生累计完成和 1h 滚动 trials/hour，前端原生 canvas 支持缩放/平移/框选/重置/hover。
- `orchestrator/launch.py`：一键启动 core + 两个面板，前台 supervisor。
- `examples/` 与 `tests/`：fake 任务/搜索空间、120 个通过测试（Windows 另有 2 个 POSIX-only skip）。

尚未在真实硬件验证：

- NVIDIA 实卡路径（本机无 GPU；NVML 代码按接口实现）。
- 昇腾路径（仅保留 `kind=npu` / `ASCEND_RT_VISIBLE_DEVICES` 接口，未实现 DCMI/npu-smi 采样）。
- Linux cgroup / Windows Job Object 硬隔离。
- 多机、多卡任务、环节级编排。

已知限制：

- Launcher 目前只有前台 supervisor，`--detach`/PID 文件未实现。
- 资源面板是基础表格/条形图，未做任务详情页交互。
- 目标计数可能因在飞/失败略超或略少；队列重启对账未实现。
- 冷启动纯随机 K=3，极端大占用覆盖有限。
- 失败不反馈 Optuna 目标（按约定）。
- 容器/共享宿主的外部占用只能近似估计。
