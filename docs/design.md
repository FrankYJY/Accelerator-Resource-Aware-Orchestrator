# 设计草案 v0.1

> 读者：维护者 ｜ 状态：P0 核心已实现（`orchestrator/`） ｜ Owner: 项目维护者 ｜ 更新触发：设计、行为或默认值变化
> 需求见 [demand.md](./demand.md)，详细说明见 [design_detailed.md](./design_detailed.md)，验证见 [VERIFICATION.md](./VERIFICATION.md)。
> 本文记录已确认的决策、当前建议和待定项；未确认的用「待定」标注。

## 1. 已确认的约束

- 环境：Windows（NVIDIA，Git Bash + conda）/ Linux 容器（NVIDIA、昇腾）；Windows 不做昇腾。
- 任务：一个任务占一张卡；允许一张卡同时跑多个任务。
- 入口：直接调用 sh / python 命令，不强制 Python 包装；任务一律以子进程执行，不做进程内函数调用。
- 调度不预测任务时长；时长只记录用于统计。
- 生成器与执行/资源管理解耦；执行侧不修改任务参数（放置/延迟不算修改）。
- HPO 先用 Optuna，接口可替换。
- Optuna 模式冷启动必须存在；冷启动期间所有生成的 trial 都运行。网格模式默认 ramp，可选 K 轮冷启动（仍过滤 never_fits）。
- 数据库先用 SQLite；监控数据不写入 Optuna 库。
- 设备可见性环境变量由 Runner 设置一次，任务内部不再修改。
- 失败不污染 Optuna 目标；先只记录，后续再决定是否反馈给生成器。
- 当前只有一个流水线族：同一入口/工作流、仅超参数不同的一组任务（单 study = 单超参空间）。`family` 仍作为元数据保留，为未来多族留口子。
- 路径基准：`base_dir`（null = 配置文件目录）；相对 `experiment_root`、`source.sys_path`、task `cwd` 都以它为准；绝对路径原样。
- 目录：`<experiment_root>/tasks/trial-XXXXXX/` 是 experiment_dir；`.orchestrator/` 是 task_dir（config/result/monitor/logs）。
- 目标模式：`target_trials`（study 累计）/ `increment_trials`（本次增量）最多一个非 null；两个 null = 无上限，Ctrl+C 或 stop 文件强制停；`drain` 文件只停止生成，让队列/运行中任务跑完；SSH 断开后可用 `python -m orchestrator.stop --config/--root` 从任意终端停止。
- 续跑：同一 study root 加载已有 study，新 trial 追加；旧 RUNNING 在获得 active-run 租约后自动标 FAIL；队列/在飞任务不恢复。
- 同一 study root 只允许一个 active dispatcher；启动检查 `active_run.json`，活跃则报错退出；PID 活着但心跳过期默认拒绝，`--force` 才接管。

## 2. 分层与职责

```
TaskSource (Optuna adapter)
   │ ask/tell
   ▼
Dispatcher ──► Predictor
   │ spawn
   ▼
Runner ──► task (sh/python pipeline)
   │
Monitor
```

- TaskSource：`ask() -> TaskSpec`，`tell(task_id, TaskResult)`；Optuna 适配器。
- Dispatcher：FIFO 队列、准入、放置、目标计数、trial 状态；单进程。
- Predictor：资源需求分位数 + 可行性 + 置信度；消费监控历史。
- Runner：子进程生命周期、env、进程树、超时、host 内存看门狗、结果收集。
- Monitor：进程树采样 + 整机采样；输出到文件。
- 每层返回结构化结果，供调用者做流程控制。

## 3. 调度

### 3.1 FIFO + 队首预留不变量

- 队列按任务生成顺序，队首 H 有预留权。
- 每个任务启动前把其**预测峰值**加入全局 reservation ledger；整个任务生命周期持有，任务结束/失败/超时/OOM/取消/启动失败后释放。
- 当前实际用量不释放 reservation；如果实测峰值超过预约，只上调预约并阻止新任务，不驱逐已启动任务。
- `available(C) = 卡容量 - 固定外部余量 - 已预约峰值 - 新任务预测峰值`。
- H 到达：
  - 当前实际安全检查通过，且 reservation 计划容量通过 → 启动。
  - 否则等待；等到前面的任务释放 reservation 后重试。
- 后续任务 T 回填前做同样的 reservation 和队首不变量检查。
- host 内存是全局资源，同样进入 reservation；`host_mem.reserve` 作为固定外部 headroom。
- 并发上限：`scheduler.max_running`（全局同时在跑）和 `scheduler.max_running_per_device`（每卡同时在跑）；null = 不限，超限只等待，不驱逐运行中任务；冷启动/ramp/正常调度都受约束。
- `max_pending` 只限制队列深度；`max_outstanding` 限制 queued + running，null 时回退 `max_pending`。它限制 TPE 并发 ask 的未完成 trial 数。
- `d_H > 单卡容量` 或 `d_H > host 容量` → `never_fits`，跳过。
- 不绑定具体卡；每次任务完成/新任务到达重新检查。
- 可选启动节流：`min_start_interval_s` 控制两次任务启动之间的**全局**最小间隔（冷启动/队首/回填共用）；0 = 关闭。

### 3.2 冷启动

- 阶段 A：所有生成的 trial 都运行；每卡同时 1 个任务；K 默认 3，可配置。
- 冷启动任务仍加入 reservation ledger；由 Dispatcher 内部 `force` 控制位允许其在预约容量检查不通过时启动，并标记 forced/overcommitted。实际 host 安全线仍生效。
- K = 每张卡在冷启动期间**串行尝试**的任务数（成功/失败都算），不是并发数；总冷启动任务数 = K × 卡数（当前单族）。
- 设备间并行；单卡上一个跑完再跑下一个。建议用全局队列按空闲卡取任务（K 为平均值）；若要严格每卡 K 个，用每卡队列。
- 若希望冷启动全部是随机采样，Optuna 的 `n_startup_trials` 应不小于 K × 卡数，或阶段 A 改用 RandomSampler。
- 由 Optuna 的 startup/随机阶段产任务；冷启动纯随机，不显式加入极值配置。
- K=3 时总样本约 3 × 卡数；对宽搜索空间的极端大占用覆盖有限，阶段 B 用保守上界，并靠在线失败样本学习。
- 记录失败：`vram_oom`、`host_oom_guard`、`timeout`、`nonzero_exit`、`invalid_config`。
- host 内存看门狗在冷启动期间仍然生效（唯一例外）。
- 阶段 B：预测准入。
- 当前单族，K 按卡计即可；未来多族时再讨论按族覆盖。

### 3.3 网格模式（source.kind=grid）

- 用户提供 `grid() -> list[dict]` + `build_task`；不需要 `suggest`。
- 每个 `(组合, replicate)` 是一条固定参数的 study trial；不做 TPE。
- 目标由 source 枚举总数决定（`target_mode=source`），枚举完 `ask()` 返回 None。
- 调度：默认先每卡 1 个（ramp），之后正常准入/一卡多任务；`cold_start.enabled=true` 且 `per_device>0` 时优先走 K 轮冷启动，结束后再按预测装箱。冷启动期间仍对空系统都放不下的组合记 `skipped_never_fits`/PRUNED，不强行启动。
- 覆盖语义：终态（COMPLETE/FAIL/PRUNED）即算覆盖；续跑扫描 study 的 `phase=grid` + `replicate`/`grid_key`，跳过终态；RUNNING 由 active-run 自动标 FAIL。
- 监控/任务目录/资源面板与 optuna 模式相同；旧 TPE 模式不变。

### 3.4 选卡策略

- 卡集合由 `devices` 或 `device_indices` 决定：`null` 自动检测全部；`device_indices: [0,1,2,5]` 启动时通过 NVML 解析 UUID/总显存，只对这些卡做准入和放置；`devices` 用于手写 UUID/容量/名称；两者互斥。
- 显式选择时索引错误或 NVML 不可用会启动失败，不静默回退到全部卡。
- `scheduler.placement_policy` 控制“已经放得下的卡中选哪张”，不改变 `can_place_now` 的显存/host 余量判断。
- `least_loaded`（默认）：选剩余显存最大的卡；`free_now` 以实测 NVML used 为下限，并预留运行中任务估计，估算偏小或为 unknown 时也能把任务摊开。
- `best_fit`：选剩余显存最小但放得下的卡，紧打包。
- `first_fit`：选 device index 最小且放得下的卡。
- `round_robin`：设备轮转；其他策略按 device index 升序做确定性 tie-break。
- `by_utilization`：选 GPU 利用率最低的卡；无利用率数据时回退 `least_loaded`。
- 策略注册在 `AdmissionController` 的 `POLICY_REGISTRY`；配置非法值启动即报错。
- reservation 容量额外扣除 `scheduler.vram_reserve_mib`（每卡固定外部显存余量）和 `host_mem.reserve`。

## 4. 监控

### 4.1 数据布局

每个任务元数据目录（`task_dir = <experiment_root>/tasks/<task_id>/.orchestrator`）：

```
<task_dir>/
    config.json
    result.json      # 任务写的最终返回值
    logs/
    resource_monitor/
        meta.json    # task_id, trial_id, config hash, device uuid, start/end, status, error_type
        samples.jsonl# 原始采样；vram_bytes 可为 null（unknown）；pid_vram_bytes 是候选
        summary.json # 每资源 peak/mean/p95/p99；vram_bytes.source=pid/self_report/nvml_delta/unknown
        self_report.json # 可选：任务自报 {"peak_vram": bytes}，PID 不可用时优先
```

实验根目录：

```
<experiment_root>/resource_monitor/
    system.jsonl     # 整机：CPU、内存可用、每卡 total/used/util、外部占用
    index.jsonl      # 每任务一行汇总/索引（由 dispatcher 写）
```

### 4.2 采集与汇总

- 一个 Monitor 模块，两种用法：
  - Runner 内的 TaskMonitor：采自己的进程树，写任务目录。
  - Dispatcher 内的 SystemMonitor：采整机 + 外部占用，写 system.jsonl。
- 不另起第二套全局 per-task monitor；全局只需要 system 流 + index。
- 汇总 = index（一任务一行）+ 每任务 summary；原始数据留在任务目录。
- 原始数据用 JSONL，追加写、批量 flush；任务被 kill 时最多丢最后几秒。
- 采样 1s 级；长任务事后可降采样。
- host 内存优先 `psutil.memory_full_info().pss` 对进程树求和；PSS 不可用回退 RSS，并记录 `host_source`/`host_known`。
- 任务级显存：Runner 在 Popen 前取整卡 used 基线，TaskMonitor 采样 `max(0, now - baseline)`；只有当该卡 NVML GPU 进程数恰好为 1 时才采信，否则 `vram_bytes=null` / `source=unknown`。
- 启动前编排器运行 PID probe：短生命周期 CUDA 进程分配显存并持有；检查 probe PID 是否出现在 NVML process list。达到 `required_matches` 且成功 probe 全部匹配后，整个 run 进入 `pid` 归因模式。
- PID 模式：TaskMonitor 每个采样点始终计算 `sum(NVML process used for task tree pids)`；本任务有匹配 PID 且值 > 0 时优先使用，否则回退 self-report / device-delta / unknown。
- 任务可以写 `<workdir>/resource_monitor/self_report.json`（`ORCH_SELF_REPORT_PATH`），提供 `{"peak_vram": bytes}`；PID 不可用时 Runner 优先用自报峰值。
- 不做 in-band 全任务 PID 集合发现；probe 未确认时直接走回退链，避免等待第一波任务。
- 没有真实测量时，predictor 用稳定的默认/family 回退，并记录 `host_known=false` / `vram_known=false`；不把 estimate 当实测，也不把 unknown 当成 0。
- OOM 记录只保留观测下界；`safety_factor` 只在最终估计时应用一次，不做历史递归。
- 监控数据不写入 Optuna SQLite。
- RSS 求和会重复计算共享页；PSS 用于准入，RSS 仅保留诊断。

### 4.3 host 内存看门狗

- 两层：
  - 准入保留：`available_host - 预测峰值 ≥ reserve`。
  - 运行期：每 1s 检查 available；低于软阈值停止新任务；低于硬阈值杀一个大占用任务并标记 `host_oom_guard`。
- `reserve` 是**空闲余量**（free floor），不是单任务最大占用。
- 默认 `reserve = max(5 GiB, 5% × 总内存)`：两个下限**同时满足**，取较大者；不是 min，也不是二选一。
  - 64 GiB → max(5, 3.2) = 5 GiB；128 GiB → max(5, 6.4) = 6.4 GiB；512 GiB → max(5, 25.6) = 25.6 GiB。
- 软阈值 = reserve；硬阈值 = reserve / 2；连续多次低于硬阈值再杀，避免抖动误杀。
  - 64 GiB → 软 5 / 硬 2.5 GiB；128 GiB → 软 6.4 / 硬 3.2 GiB；512 GiB → 软 25.6 / 硬 12.8 GiB。
- 实现时变量名/注释写明：`host_mem_reserve` 是空闲余量，不是单任务内存上限。示例：

  ```python
  def host_mem_reserve(total_bytes: int) -> int:
      """空闲余量下限（free floor），不是单任务内存上限。

      reserve = max(5 GiB, 5% * total)：两个下限同时满足，取较大者。
      64 GiB -> 5 GiB; 128 GiB -> 6.4 GiB; 512 GiB -> 25.6 GiB.
      """
      return max(5 * GiB, int(total_bytes * 0.05))
  ```
- 目的：避免宿主 OOM killer/系统卡死；显存 OOM 不在此列（只死单个流水线）。
- 后续可选：Linux cgroup / Windows Job Object 做硬隔离。

## 5. 失败与目标计数

### 5.1 失败处理

- 记录失败原因与资源轨迹；预测器把失败作为删失数据（需求 ≥ 实际）。
- 不回灌 Optuna 目标，不污染目标值；通过 `max_asked` 防止无限提案。
- 是否回灌可行性信号：待定，后续可选。

### 5.2 目标计数与已知简化

- Dispatcher 自己维护 `queued/running/done/skipped`，不直接用 Optuna 的 RUNNING。
- 目标模式：
  - `target_trials`：study 累计目标；启动时从 storage 取 baseline（COMPLETE 或总 trial 数，取决于 `count_mode`）。
  - `increment_trials`：本次 dispatcher 的增量目标。
  - 两个都 null：无上限，Ctrl+C / stop 文件强制停；启动打 warning。
  - `drain` 文件只设置 `stop_asking`，停止生成新 trial；队列和 running 继续，完成后 `mode=done`。
  - `max_asked` 仍是安全阀。
- 统计策略 `count_mode` 与目标模式正交：
  - `completed_running`：只数 COMPLETE + 实际 running；跳过/失败不计。
  - `asked`：asked/总 trial 数，包含跳过/失败。
- 已知简化：最终完成数可能略少于/略多于目标（在飞、跳过、失败）；不做补偿重试。
- 队列有界（`max_pending`），避免大量 RUNNING 空挂；`max_outstanding` 限制 queued + running。
- 续跑加载已有 study；旧 RUNNING 在 active-run 租约获取后自动标 FAIL；队列不持久化。

### 5.3 TPE 并发采样

- 创建 `TPESampler(constant_liar=True, ...)`，让 RUNNING trial 以虚拟目标参与建模；否则纯类别空间在 ask 快于完成时会反复给出同一配置。
- `max_outstanding` 限制已 ask 未完成数量；旧版 Optuna 不支持 `constant_liar` 时记录 warning，并依赖该上限减轻轻微重复。
- 纯类别空间仍建议增加有意义的连续维度；这不是调度正确性的前提，但能进一步降低重复率。

## 6. Runner 契约

- TaskSpec：`command`（argv，直接 sh 或 python，两者都是子进程）、`workdir`（task_dir：config/result/monitor/logs）、`experiment_dir`（任务实验文件夹，bash 产物）、`cwd`（执行目录，省略时用 base_dir；相对时按 base_dir）、`env`、`result_path`、`timeout`。
- `cwd` 只设置 `Popen(cwd=...)`；`$0` 是 command 的 argv[0]，复制脚本会改变它，Runner 不修复。
  - sh: `["bash", "pipeline.sh", "--config", ...]`
  - python: `["python", "-m", "my_pipeline", "--config", ...]`
- 设备可见性 env 只设一次：`CUDA_VISIBLE_DEVICES` / `ASCEND_RT_VISIBLE_DEVICES`。
- 少量关键参数通过 CLI 或 env 传入：config、workdir、result、task_id。
- 结果：任务写 `result.json`（路径可由 `ORCH_RESULT_PATH` 给出）；退出码 0 + 结果文件 = 成功；非 0 = 失败；缺失 = 失败。
- Runner 负责进程树清理、超时、host 内存看门狗。
- 不额外包装任务逻辑。

## 7. 数据库

- Optuna：SQLite + WAL + `busy_timeout`；单 dispatcher 单写者。
- 规模大/多 dispatcher：PostgreSQL。
- 监控：文件（JSONL/JSON），不占 Optuna 库。
- Active-run：`<experiment_root>/orchestrator/active_run.json` 心跳；活跃则拒绝第二个 dispatcher；stale 接管后把旧 RUNNING 标 FAIL。

## 8. 可视化与运行状态（可选）

- 可视化是**可选组件**，与核心调度/监控解耦，分开启动：
  - 核心：dispatcher + monitor + runner，独立常驻，不依赖任何面板；
  - 资源面板：自定义，只读文件，独立进程；
  - HPO 面板：官方 `optuna-dashboard`，独立进程。
- 资源面板：
  - FastAPI + 静态页 + 原生 canvas（不依赖外网 CDN）；前端每 2s 轮询（可配置），自动刷新，不需要手动点；
  - 显示主机/每卡/任务/队列/看门狗/告警、资源历史；新增 Study throughput：累计完成（只算 succeeded）+ 1h 滚动吞吐量（trials/hour），x 轴为时间；图表支持滚轮缩放、拖动平移、Shift+拖动框选、双击重置和 hover；
  - 数据源：`resource_monitor/index.jsonl`、`system.jsonl`、每任务 `summary.json`/`samples.jsonl`；`orchestrator/state.json`（dispatcher 每几秒原子写：队列、运行中、计数、看门狗状态）、`decisions.jsonl`；吞吐量从 `index.jsonl` 的 `status`/`ended_at` 派生，不新增 core 写路径；
  - 自定义代码放在 `orchestrator/dashboard/resource/` 子包，启动入口独立。
- HPO 面板：`optuna-dashboard` 读同一个 Optuna SQLite，支持 RUNNING trial 的近实时刷新；不自研；可只保留启动脚本/配置。
- 生命周期：面板是只读消费者，可随时关闭/重启；实验结束后仍可指向历史实验根目录查看；不启动面板不影响实验和数据采集。
- 启动：核心一条命令（runner 子进程由核心自动起）；两个面板各自一条命令、可选启动；可另加 `scripts/start_panels.sh` / `stop_panels.sh` 便捷脚本，但保持可独立启动。
  - `python -m orchestrator.run --config <exp.yaml>`
  - `python -m orchestrator.dashboard.resource --root <experiment_root> --host 0.0.0.0 --port <port>`
  - `optuna-dashboard sqlite:///<db_path> --host 0.0.0.0 --port <port>`
### 8.1 一键启动器（launcher）

- 入口：`python -m orchestrator.launch --config <exp.yaml>`；也可用 `scripts/start_all.sh` 包装。
- 顺序：core → 等就绪（`state.json` / Optuna DB）→ 资源面板 → HPO 面板。
- 前台 supervisor：Ctrl+C 先停两个只读面板，再让 core 优雅退出；core 自己退出则自动停面板。
- 面板启动失败（端口占用、`optuna-dashboard` 未安装）只告警，不影响 core。
- 拆分：`--no-panels` 只跑 core；`--only-panels` 只起面板；单服务命令仍可独立使用。
- 日志：`<experiment_root>/logs/{core,resource_panel,hpo_panel}.log`。
- `--detach` + PID 文件仍为后续可选；P0 用前台 supervisor。`python -m orchestrator.stop` 已实现，不依赖 launcher 存活。
- launcher 只是父进程/监督者，不进入核心链路，不改变服务解耦。
- Optuna Dashboard 注意：排队中的 trial 也显示 RUNNING；用 `trial.set_user_attr("queue_state", ...)` 标注，或接受该差异。
- 部署：端口可配置，绑定 `0.0.0.0`，研发局域网内其他机器可访问；不做反代/鉴权。
- SQLite 开 WAL，避免 dashboard 读被 dispatcher 写阻塞。

### 8.2 停止 CLI（orchestrator.stop）

- 入口：`python -m orchestrator.stop --config <yaml>` 或 `--root <experiment_root>`；只需稳定锚点，不依赖原终端/原命令行。
- 发现顺序：`orchestrator/active_run.json`（权威 pid/pgid/starttime）→ 回退扫描 `python -m orchestrator.run` + 配置绝对路径/实验根目录 → launcher 子进程/`panels.json` launcher。
- 安全：排除 `bash -c` 包装、stop 自身及全部祖先、其他实验；marker/state 的 PID 启动时间校验，PID 复用拒绝 kill；`--force` 只允许回退扫描，不绕过身份校验。
- 顺序：快照后代 → SIGTERM 核心（等价 Ctrl+C）→ 等待 `--wait` → SIGKILL → 核心退出后清理剩余试次 → 面板（除非 `--keep-panels`）。核心优先，避免试次被杀后被调度器重拉。
- 试次归属：Runner 每个试次 `start_new_session=True`，`state.json` 记录 `pid/pgid/pid_starttime/pid_create_time`；停止用 `killpg`，旧实验缺 `pgid` 时回退进程树。
- 面板：launcher 写 `orchestrator/panels.json`（pid/starttime）；`--keep-panels` 写 `keep_panels` 标记，launcher 在 finally 中消费并保留面板。
- `--via-file`：写 `orchestrator/stop` 作为首触发，用于信号被屏蔽或 Windows 需要核心收尾；超时仍升级 SIGKILL。
- Windows：无进程组，`SIGTERM` 是强制终止；进程树用 psutil，优雅停止优先 `--via-file`。
- `--detach`/PID 文件仍不做；stop CLI 不依赖它。

### 8.3 暂停与继续（pause）

- `orchestrator/pause` 文件存在 = 暂停；文件不自动删除，重启 core 后仍暂停。
- 暂停期间：`_maybe_ask` 不生成新 trial；`_schedule` 不启动队列任务；运行中任务继续并照常监控；`stop_asking` 保持 false，避免 `_is_done()` 误判结束。
- 恢复：删除文件后，下一次循环恢复 ask/调度；已完成 trial 不重跑，队列中未开始的任务继续启动。
- 状态：`mode=paused`、`paused=true`、`pause_file=<path>`；暂停期间不得把 `stop_asking` 置 true。
- 优先级 `stop > drain > pause`；drain 表示“让已有队列/运行任务跑完”，因此 drain 存在时 pause 不阻止启动。
- 不做进程冻结（SIGSTOP/SIGCONT），也不做任务级 checkpoint；暂停不是任务恢复机制。
- 暂停期间不检查/推进目标收尾；恢复后才按目标计数继续或结束。

## 9. 待定

- 看门狗阈值需在目标机器上校准。
- 失败任务是否自动重试一次（单独占卡）。
- 采样间隔、原始数据保留/降采样策略。
- SystemMonitor 放 dispatcher 线程还是独立进程。
