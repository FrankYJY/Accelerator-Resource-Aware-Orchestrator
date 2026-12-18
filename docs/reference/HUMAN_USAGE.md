# 运行与运维

> 读者：实验操作者 ｜ 状态：当前 ｜ Owner: 项目维护者 ｜ 更新触发：命令、状态文件、面板、停止方式变化

## 1. 一次实验的正常流程

1. 准备配置：Optuna/TPE 复制 `examples/config.example.yaml`；网格复制 `examples/config.grid.example.yaml`。设置 `base_dir`、`experiment_root`、`source`、目标字段（网格留空）；Optuna 默认启用 `cold_start`，网格可选启用；两种模式都要看 `host_mem`。
2. 启动前检查：磁盘空间、host 可用内存、`nvidia-smi`/设备可见性、端口占用。启用 `monitor.pid_probe` 时，核心会先运行 2~3 个短 CUDA probe，可能增加十几秒启动时间；probe 失败只回退，不阻塞实验。
3. 启动核心：
   ```bash
   python -m orchestrator.run --config <CONFIG_PATH>
   # 或 core + 两个面板
   python -m orchestrator.launch --config <CONFIG_PATH>
   ```
4. 观察状态（见下）。
5. 正常结束或手动停止。

## 2. 看状态

### 2.1 调度状态

`<EXPERIMENT_ROOT>/orchestrator/state.json` 按配置 `state_write_interval_s` 原子更新（默认 2 秒）：

```bash
python -m json.tool <EXPERIMENT_ROOT>/orchestrator/state.json
```

重点字段：

- `mode`：`cold_start` / `running` / `paused` / `stopping` / `done`
- `counts`：`asked / queued / running / completed / failed / skipped / cancelled`
- `target_mode` / `target_trials` / `increment_trials` / `source_total_trials` / `cumulative_baseline`：目标模式与计数
- `max_pending` / `max_outstanding`：队列深度 / queued + running 上限（`max_outstanding` 是生效值）
- `queue` / `running`：任务、trial、设备、估计资源；`running` 还含 `pid` / `pgid` / `pid_starttime` / `pid_create_time`，供停止与 PID 复用校验
- `system`：host 总量/可用、每卡 used/total/external/free
- `watchdog`：`below_hard`、`reserve_bytes`、`hard_bytes`
- `scheduler`：`placement_policy`、`max_running`、`max_running_per_device`、`running_by_device`、`vram_attribution`、`reservations`、`min_start_interval_s`、`last_start_ts`、`next_start_ts`、`start_gate_blocked`
- `cold_start`：是否阶段 A、剩余预算
- `paused` / `pause_file`：是否暂停生成/启动，以及 pause 文件路径
- `stop_asking`：是否已停止生成新 trial（pause 不会置为 true）

### 2.2 资源数据

- 任务实验目录：`<EXPERIMENT_ROOT>/tasks/<task_id>/`（`experiment_dir`，bash 产物）
- 单任务元数据：`<EXPERIMENT_ROOT>/tasks/<task_id>/.orchestrator/`
  - `resource_monitor/samples.jsonl`、`summary.json`、`meta.json`
  - `resource_monitor/self_report.json`（可选，任务自报 VRAM 峰值）
  - `result.json`、`config.json`、`logs/`
- 整机时间线：`<EXPERIMENT_ROOT>/resource_monitor/system.jsonl`
- 任务索引：`<EXPERIMENT_ROOT>/resource_monitor/index.jsonl`
- 准入决策：`<EXPERIMENT_ROOT>/orchestrator/decisions.jsonl`
- active-run 标记：`<EXPERIMENT_ROOT>/orchestrator/active_run.json`（含 core `pid` / `pgid` / `pid_starttime` / `pid_create_time`）
- 面板标记：`<EXPERIMENT_ROOT>/orchestrator/panels.json`（launcher 启动面板后写入，供任意终端停止）
- 停止/排空信号：`<EXPERIMENT_ROOT>/orchestrator/stop`、`orchestrator/drain`
- 暂停信号：`<EXPERIMENT_ROOT>/orchestrator/pause`（存在即暂停；不会在启动时自动删除）
- 保留面板标记：`<EXPERIMENT_ROOT>/orchestrator/keep_panels`（`orchestrator.stop --keep-panels` 临时写入，launcher 消费）

### 2.3 日志

- 核心：`<EXPERIMENT_ROOT>/logs/core.log`
- 资源面板：`<EXPERIMENT_ROOT>/logs/resource_panel.log`
- HPO 面板：`<EXPERIMENT_ROOT>/logs/hpo_panel.log`
- 单个任务：`<EXPERIMENT_ROOT>/tasks/<task_id>/.orchestrator/logs/stdout.log`、`stderr.log`

### 2.4 active-run 标记

`<EXPERIMENT_ROOT>/orchestrator/active_run.json` 由 core 心跳维护：

- 正常启动/运行：存在，`heartbeat_at` 每 5s 更新；
- 正常停止：删除；
- 崩溃/强杀：留下 stale 标记；
- 启动第二个 core：若标记活跃，直接报错退出；
- 标记 stale：新 core 接管，并把旧 `RUNNING` trial 标 FAIL；
- PID 活着但心跳过期：默认拒绝，确认后可加 `--force` 接管。

### 2.5 面板

- 资源面板：`http://<HOST>:<PORT>/`，默认示例 8010；总览、设备、队列、运行中、资源历史、Study throughput、任务表。
  - Study throughput：累计完成（只算 succeeded）+ 1h 滚动吞吐量（trials/hour），x 轴为墙钟时间；数据来自 `resource_monitor/index.jsonl`，面板重启后历史仍在。
  - 图表操作：滚轮缩放、拖动平移、Shift+拖动框选、双击重置；hover 显示时间、累计完成、窗口内完成数和吞吐量。
- HPO 面板：`http://<HOST>:<PORT>/`，默认示例 8011；Optuna 官方 Dashboard，读同一个 SQLite。
- 前端资源面板每 2 秒轮询；面板可随时关闭/重启，重开指向同一实验根目录仍可看历史。
- 研发局域网、无鉴权；不要直接暴露到公网。

### 2.6 网格模式

网格示例：`examples/config.grid.example.yaml` + `examples/fake_grid.py`；Optuna/TPE 示例：`examples/config.example.yaml` + `examples/fake_search.py`。

配置 `source.kind=grid` 时：

- `state.json` 的 `target_mode=source`、`source_total_trials=len(grid)×replicates`；
- `scheduler.ramp_one_per_device=true`：默认 ramp，先每卡最多 1 个任务，然后正常一卡多任务；
- 网格启用 `cold_start` 时以 `cold_start` 段为准，ramp 关闭；K 轮结束后进入预测装箱；
- study 里每个 `(组合, replicate)` 一条 trial，`user_attrs` 有 `phase=grid`、`replicate`、`grid_key`；
- 空系统都放不下的组合记 `PRUNED`/`skipped_never_fits`，算已覆盖，不强行启动；
- 续跑同一 study root 时自动跳过终态单元格，RUNNING 由 active-run 接管后标 FAIL；
- 网格跑完 source 返回 None，实验结束，没有 TPE 阶段。

### 2.7 TPE 并发与未完成 trial

- `max_pending` 只限制队列深度；`max_outstanding` 限制已 ask 未完成（queued + running）总数，`null` 时回退为 `max_pending`。
- TPE 模式下每个 `ask()` 都是一条 RUNNING trial；并发 ask 时设置 `max_outstanding`，避免大量未完成 trial 让采样器反复看到同一个已完成集合。
- sampler 默认启用 `constant_liar=True`（RUNNING trial 以虚拟目标参与建模）。`core.log` 出现 `does not support constant_liar` 说明 Optuna 版本过旧，只能依赖 `max_outstanding` 限制重复。
- 纯类别空间仍可能产生重复配置；重复率检查与 SQL 见 [TROUBLESHOOTING.md](./TROUBLESHOOTING.md) §2.27。

### 2.8 只使用部分卡

默认 `devices: null` 使用所有检测到的卡。只使用部分物理 GPU：

```yaml
device_indices: [0, 1, 2, 5]
```

- 启动时通过 NVML 解析 UUID 和总显存；`monitor.enable_gpu` 必须可用，索引不存在会启动报错。
- 与 `devices` 互斥；`devices` 用于手写 UUID/容量/名称的场景。
- 只有列表中的卡参与准入、放置、每卡并发上限和 reservation；任务内部只看到一张卡，编号 `cuda:0`。
- 修改后需重启 core；运行中的实验不热加载配置。

## 3. 健康检查

建议每次查看：

- `mode` 是否在推进；`counts.running`/`queued` 是否合理；
- `watchdog.below_hard` 是否持续大于 0；
- `system.host_available_bytes` 是否低于 `watchdog.reserve_bytes`；
- 每卡 `free_vram_bytes` 是否长期为 0；`scheduler.placement_policy` 是否符合预期，任务是否分布在多张卡；
- `scheduler.running_by_device` 是否超过 `max_running_per_device`，总 running 是否超过 `max_running`；
- TPE 模式下 `max_outstanding` 是否过小/过大；已完成 trial 的配置重复率是否异常（检查方法见 [TROUBLESHOOTING.md](./TROUBLESHOOTING.md) §2.27）；
- `scheduler.reservations.overcommitted` 是否为 true、预约是否在任务结束后释放；避免账本卡死；
- 任务 `summary.json` 的 `host_mem_bytes.source` 是 `pss` / `rss` / `unknown`；`vram_bytes.source` 是 `pid` / `self_report` / `nvml_delta` / `unknown`；unknown 不是 0；`pid_vram_bytes` 是始终采集的候选；
- `index.jsonl` 最近任务的 `status` 是否大量 `failed` / `vram_oom` / `host_oom_guard` / `timeout`；
- `orchestrator/active_run.json` 的 pid 是否存活；`panels.json` 是否存在过期面板 pid；`stop`/`drain`/`pause`/`keep_panels` 是否有残留信号；
- 资源面板 `/api/overview` 是否 200（Windows 代理环境用 `curl --noproxy "*"`）。

## 4. 暂停、停止与继续

### 4.1 暂停与继续（pause）

暂停生成和启动，不杀运行中任务：

```bash
python -m orchestrator.pause --config <CONFIG_PATH>
python -m orchestrator.pause --root <EXPERIMENT_ROOT>
python -m orchestrator.pause --config <CONFIG_PATH> --status
python -m orchestrator.pause --config <CONFIG_PATH> --resume
```

也可以直接 `touch`/`rm <EXPERIMENT_ROOT>/orchestrator/pause`。`orchestrator.launch` 启动成功后会打印 stop 和 pause/status/resume 命令提示，可直接复制执行。

- 暂停：不再 ask 新 trial，队列保留但不启动；运行中任务继续跑完并照常监控。
- 继续：删除 pause 文件后，继续生成 trial 并启动队列；不会重跑已完成任务。
- `state.json`：`mode=paused`、`paused=true`、`stop_asking=false`；`pause_file` 是文件路径。
- pause 文件不会在 core 启动时自动删除；重启后仍暂停，需要显式 resume。
- 优先级 `stop > drain > pause`：有 drain 时允许队列/运行中任务跑完，pause 不再阻止启动；有 stop 时直接取消。
- 暂停不是冻结进程，也不是任务级 checkpoint；重启 core 后未完成任务不会恢复。
- 暂停期间不会因为目标达成而自动收尾；恢复后才会按目标计数继续/结束。

### 4.2 从任意终端停止（orchestrator.stop）

SSH 断开、终端丢失，但核心和试次仍在后台时，用配置路径或实验根目录作为稳定锚点；不要用 `ps` / `pkill -f python` 猜进程：

```bash
# 只查看将停止的核心/试次/面板，不杀
python -m orchestrator.stop --config <CONFIG_PATH> --dry-run
python -m orchestrator.stop --root <EXPERIMENT_ROOT> --dry-run

# 真正停止
python -m orchestrator.stop --config <CONFIG_PATH>
python -m orchestrator.stop --root <EXPERIMENT_ROOT>
```

- `--config` 与 `--root` 二选一；同时给时 `--root` 优先。
- 默认要求交互确认；脚本/非交互场景加 `--yes`。
- `--wait` 是核心优雅退出等待秒数（默认 30），超时后 SIGKILL；核心退出后仍存活的试次/面板再 SIGTERM，最多等 10 秒，再 SIGKILL。
- `--via-file` 写 `<EXPERIMENT_ROOT>/orchestrator/stop` 而不是先发 SIGTERM；用于信号被屏蔽或 Windows 需要核心自己收尾的场景。文件会保留，下次 core 启动时清理。
- `--keep-panels` 保留 8010/8011 面板，只停核心和试次；面板随后可用同一条命令再停。
- `--force` 只用于 active-run marker 指向已复用的 PID、需要回退扫描其他核心的场景；不会绕过 PID 启动时间校验。
- 退出码：0 干净或已停止，1 参数/确认错误，2 仍有残留或不安全 marker。

停止顺序是核心优先：先 SIGTERM 核心（等价 Ctrl+C），让核心取消队列/运行中任务，避免先杀试次后被调度器重拉；核心退出后才清理仍然存活的试次。试次归属来自进程组（Runner 每个试次独立 session）和 `state.json` 的 `pgid`，不依赖项目自己的命令行参数。PID 复用、stop 自身及祖先进程都会被排除。

如果核心异常退出后 `active_run.json` 还在，命令会提示；下次启动 core 需要时用 `python -m orchestrator.run --force`（先确认没有核心在跑）。

### 4.3 正常停止

- 前台运行：`Ctrl+C`。
- 如果由 launcher 启动：launcher 的 `Ctrl+C` 会先停面板，再通过 `<EXPERIMENT_ROOT>/orchestrator/stop` 让 core 优雅退出；core 自己的信号处理也会停。
- 也可以手动创建停止文件：
  ```bash
  touch <EXPERIMENT_ROOT>/orchestrator/stop
  ```
- 无上限（`target_trials` 和 `increment_trials` 都为 null）时，启动会打 warning；`Ctrl+C` 一次或 stop 文件结束。
- stop 停止时：队列取消、运行中任务终止并标记 `cancelled`；`state.json` 最终 `mode=done`；active-run 标记删除。

### 4.4 排空停止（drain）

如果不想杀掉已排队的任务：

```bash
touch <EXPERIMENT_ROOT>/orchestrator/drain
```

- 立即停止生成新 trial；
- 队列中和正在运行的任务继续跑完；
- 全部结束后 `mode=done` 优雅退出；
- 不产生任何 `cancelled` 记录；
- `state.json` 的 `stop_asking=true`；
- core 启动时会主动删除残留 `drain`，避免上次忘记删除导致这次一启动就停止生成；drain 文件本身在本次结束后可能仍存在，下次启动时清理；
- `stop` 优先级更高：已有 `stop` 时按强制停止处理，不会等待排空；
- 同时存在 `pause` 时 drain 优先：允许队列/运行中任务继续跑完；
- grid 模式同样生效。

### 4.5 强制停止

优先用 `python -m orchestrator.stop ... --wait <秒>`；它会在优雅等待超时后自动升级 SIGKILL，不需要手工找进程。只有 `orchestrator.stop` 也失败（例如 core 处于不可中断状态、权限不足）时，才看 `logs/core.log` 并终止进程树。**先确认没有别的实验共用同一 study/DB**，不要用 `pkill -f python`。

### 4.6 停止后会发生什么

- 队列**不持久化**；重启 core 不会恢复未完成任务。
- 被强杀时 storage 里可能残留 `RUNNING` trial；下次启动获得 active-run 租约后会**自动标 FAIL**。
- 同一 study root 只允许一个 active dispatcher；第二个启动会检测 `active_run.json` 并报错退出。
- 被中断的试次产物是**残缺的**，不能当作有效结果；`result.json` 可能缺失，日志/中间文件也可能不完整。
- grid 模式下，失败、跳过和取消都记 `PRUNED`/`FAIL`，续跑会视为已覆盖；如果需要重试被 stop 打断的格子，换新的 `study.name` + `storage` + `experiment_root`。
- `active_run.json` 在优雅退出时删除；SIGKILL 或崩溃后会残留，`orchestrator.stop` 会提示，下次启动需要时用 `--force` 接管。
- 面板关闭不影响实验；实验结束后可单独启动面板看历史。`--keep-panels` 停止后 `panels.json` 仍保留，后续可用同一条 stop 命令关闭面板。
- 如果 `orchestrator/pause` 仍存在，重启 core 后会保持暂停；需要 `orchestrator.pause --resume` 或删除文件。

## 5. 重启

- **面板**：直接重启，只读文件/SQLite，历史仍在。
- **core**：会加载同一个 study，trial 继续追加；旧 RUNNING 会被标 FAIL；未完成任务/队列不会自动续跑。不要同时跑两个 dispatcher：active-run 检测会拒绝第二个。
- 续跑目标：`target_trials` 是 study 累计；`increment_trials` 是本次增量；两个都 null 是无上限。
- 如果只是看历史：只启动资源面板或 `optuna-dashboard`，不要启动 core。

## 6. 实验结束检查

- `state.json` 的 `mode=done`；
- `counts` 与 `index.jsonl` 行数对得上；
- `index.jsonl` 中失败原因是否可接受；
- 面板历史是否完整；
- 需要保留的 `runs/<experiment>` 归档；不需要的清理。

## 7. 不要做

- 不要手改 `state.json`、`index.jsonl`、Optuna SQLite；
- 不要在 core 运行时删除 `runs/` 或 `.db`；
- 不要在同一 study/DB 上启动多个 core；
- 不要把无鉴权面板暴露到公网；
- 不要杀掉不属于本次实验的进程；
- 不要假设 `result.json` 会实时刷新——它是任务结束写一次。

故障处理见 [TROUBLESHOOTING.md](./TROUBLESHOOTING.md)。
