# 验证记录

> 读者：维护者 / 评审者 ｜ 状态：当前 ｜ Owner: 项目维护者 ｜ 更新触发：代码、行为、依赖、硬件或配置变化
> 最近验证：2026-11-28

## 1. 环境

- OS：Windows 10 Pro 10.0.19045
- Python：3.12.10
- GPU：无（NVML Shared Library Not Found，GPU 监控回退为 CPU/配置设备）
- 关键依赖：psutil 7.2.2、optuna 5.0.0、PyYAML 6.0.3、pytest 9.2.0
- 面板依赖：fastapi/uvicorn 可用；测试时安装了 `optuna-dashboard`
- 数据库：SQLite（WAL）

## 2. 已执行命令与结果

| 命令 / 检查 | 结果 |
|---|---|
| `python -m pytest -q` | 120 passed, 2 skipped（Windows；skip 为 POSIX-only `/proc` starttime 与 SIGTERM graceful 用例） |
| `test_min_start_interval_spaces_task_starts` | 通过；`decisions.jsonl` 中相邻 `admit_now` 时间差 >= 配置间隔（容差 0.05s） |
| `test_cumulative_target_uses_study_baseline` | 通过；baseline=2、target=5 时本次只跑 3 个 |
| `test_active_run.py` | 通过；活跃 marker 拒绝第二个、dead PID 接管、live PID + stale heartbeat 需 `--force` |
| `test_fail_running_trials` | 通过；旧 RUNNING trial 被标 FAIL |
| `test_base_dir_resolves_relative_paths` | 通过；base_dir / experiment_root / sys_path 解析正确 |
| `test_grid_yaml_example_loads_and_validates` | 通过；网格示例指向 `examples.fake_grid`、`replicates=2`、目标字段为 null |
| `test_grid_source_records_fixed_trials_and_layout` | 通过；固定参数 trial、grid user attrs、`tasks/<task>/.orchestrator` 布局 |
| `test_grid_source_resume_skips_covered_cells` | 通过；同 study 重开时跳过 COMPLETE 单元格 |
| `test_grid_source_fail_running_is_covered` | 通过；旧 RUNNING 标 FAIL 后算覆盖 |
| `test_grid_source_runs_with_ramp` | 通过；双 CPU 伪设备 ramp 后跑完 3 格，target_mode=source |
| `test_grid_source_uses_cold_start_when_enabled` | 通过；网格显式启用 cold_start 后优先于 ramp，3 格全部 COMPLETE |
| `test_grid_cold_start_still_skips_never_fits` | 通过；网格冷启动期间仍将不可能放置的格子记 PRUNED，不强行启动 |
| `test_task_monitor_uses_device_delta_with_single_gpu_process` | 通过；整卡 used 基线 + 单 GPU 进程时 vram=delta |
| `test_task_monitor_marks_multiple_gpu_processes_unknown` | 通过；多 GPU 进程时 vram=null/source=unknown |
| `test_vram_summary_does_not_coerce_unknown_to_zero` | 通过；summary peak=null，known/unknown 样本计数正确 |
| `test_runner_prefers_task_self_reported_vram` | 通过；self_report peak 覆盖 summary，并写回 summary.json |
| `test_unknown_vram_uses_estimate_not_zero` | 通过；unknown 记录 peak=准入估计、vram_known=false |
| `test_placement_policies` / tie-break / fallback | 通过；least_loaded / best_fit / first_fit / round_robin / by_utilization 行为符合定义 |
| `test_least_loaded_accounts_for_running_allocations` | 通过；运行中任务预留后选择另一张更空的卡 |
| `test_invalid_placement_policy` | 通过；非法策略校验失败 |
| `test_unavailable_device_memory_is_unknown_not_zero` | 通过；NVML 不可用时 device_memory/device_used_vram 返回 None |
| `test_matching_probe_bytes_requires_nonzero` | 通过；probe PID 命中且 used>0 才算匹配 |
| `test_probe_requires_enough_matches` | 通过；2 次匹配 + 1 次 inconclusive 进入 pid 模式 |
| `test_probe_mismatch_forces_fallback` / `test_probe_all_inconclusive_stays_unknown` | 通过；探针失败不进入 pid 模式 |
| `test_probe_disabled_does_not_spawn` | 通过；显式关闭探针保持 unknown |
| `test_task_monitor_prefers_verified_pid_vram` / `test_task_monitor_falls_back_when_pid_not_matched` | 通过；PID 模式选中 per-PID 值，无匹配时回退 delta |
| `test_runner_keeps_verified_pid_over_self_report` | 通过；PID 已确认时 self_report 不覆盖 |
| `test_invalid_pid_probe_config` | 通过；探针 required_matches 非法时报错 |
| `test_task_monitor_reports_host_memory_source` | 通过；host 采样带 `host_known` 与 `pss`/`rss` source |
| `test_reservation_capacity_and_release` | 通过；容量限制、release 幂等 |
| `test_forced_reservation_marks_overcommit_and_blocks_normals` | 通过；force 任务标记 overcommit，普通任务被阻止 |
| `test_observed_peak_raises_reservation_only` | 通过；实测峰值只上调、不降低 reservation |
| `test_runner_self_report_preserves_host_summary` | 通过；self_report 合并不丢 host 字段 |
| `test_unmeasured_host_is_not_used_as_measured` | 通过；host 未测时不使用 estimate 作为实测 |
| `test_legacy_zero_records_are_not_measured` | 通过；旧 0 记录不进入精确历史 |
| `test_censored_uses_observed_lower_bound_without_ratchet` | 通过；OOM 记录保留观测下界，不递归放大 |
| `test_invalid_vram_reserve` | 通过；负显存余量校验失败 |
| `test_max_running_caps_global_concurrency` | 通过；index 中任务时间区间最大并发 <= 1 |
| `test_max_running_per_device_caps_per_card` | 通过；每卡最大并发 <= 1，全局 <= 2 |
| `test_invalid_max_running` | 通过；max_running=0 校验失败 |
| `test_startup_removes_stale_drain_file` | 通过；启动删除残留 drain，任务正常启动 |
| `test_drain_finishes_running_and_queued_without_cancel` | 通过；停止生成、完成已排队/运行任务、cancelled=0、mode=done |
| `test_max_outstanding_caps_queued_plus_running` | 通过；queued + running 不超过 `max_outstanding`，达到上限后不再 ask |
| `test_concurrent_asks_keep_categorical_space_diverse` | 通过；21 个已完成 + 35 次并发 ask 的纯类别空间回放，56 个 trial 中 52–53 个不同配置（验收线 ≥30）；`constant_liar=False` 对照实测 29/56 |
| `test_ask_and_tell`（constant_liar 断言） | 通过；`study.sampler._constant_liar is True` |
| `test_config.py` 的 `max_outstanding` 默认/非法值 | 通过；默认 null；`max_outstanding=0` 校验失败 |
| `test_device_indices_valid` / `test_device_indices_load_from_yaml` | 通过；`[0,1,2,5]` 校验和 YAML 解析正确 |
| `test_invalid_device_indices` | 通过；空列表、负数、重复、bool、字符串、非 list 均校验失败 |
| `test_devices_and_device_indices_are_mutually_exclusive` | 通过；同时配置时报错 |
| `test_list_devices_still_lists_all_devices` | 通过（fake NVML）；重构后 `list_devices` 仍按物理索引返回全部设备 |
| `test_devices_by_indices_returns_real_uuids_in_requested_order` | 通过（fake NVML）；按 `[0,2,5]` 返回对应 UUID/总显存，顺序保持 |
| `test_devices_by_indices_rejects_bad_inputs` | 通过；越界、重复、空列表报错并列出可见索引 |
| `test_devices_by_indices_requires_nvml` | 通过；NVML 不可用时明确报错 |
| `test_build_devices_uses_device_indices` | 通过；`run.build_devices` 走 `devices_by_indices`，不自动探测全部卡 |
| `test_build_devices_fails_if_nvml_unavailable` | 通过；NVML 不可用时启动报错，不静默回退 |
| `test_build_devices_without_selection_still_auto_detects` | 通过；未配置 devices/device_indices 时保持原自动探测行为 |
| `test_pause_stops_new_starts_and_running_finishes` | 通过；运行中写 pause 后不再 ask/启动，当前任务跑完；state `mode=paused`、`paused=true`、`stop_asking=false`；resume 后队列任务继续完成 |
| `test_pause_before_start_blocks_asking_until_resume` | 通过；启动前存在 pause 文件时不 ask、不启动；删除后恢复并完成目标 |
| `test_drain_overrides_pause_for_existing_queue` | 通过；pause+drain 同时存在时，drain 优先，已有队列任务完成 |
| `test_pause_cli_create_status_resume` | 通过；CLI 创建/status/resume，重复 resume 幂等 |
| `test_pause_cli_with_config_anchor` | 通过；只给 `--config` 时按 experiment_root 创建 pause 文件 |
| `test_pause_cli_invalid_root` | 通过；缺参数/root 不存在返回 1 |
| `test_atomic_write_json_retries_permission_error` | 通过；模拟首次 `os.replace` PermissionError，第二次成功，内容正确 |
| Windows 实核心 pause/resume | 通过；运行中 `orchestrator.pause --root` 后 `mode=paused`、running 跑完、队列保留；`--resume` 后继续生成/启动并结束。`increment_trials=2` 最终 completed=3，是既有 `completed_running` 超发语义，不是 pause 引入 |
| `test_throughput_empty_index` | 通过；无完成记录时 points 为空，unit=trials/hour |
| `test_throughput_cumulative_and_one_hour_window` | 通过；仅统计 succeeded，累计完成=3，1h 窗口内=1，throughput=1.0/h；failed 不计入 |
| `test_throughput_uses_actual_first_window` | 通过；首窗口按实际 elapsed 100s 计算，1 个完成 = 36/h，不按整 1h 低估 |
| `test_throughput_clamps_window_and_point_count` | 通过；window_s=1 钳到 60s，max_points=1 钳到 50 |
| `test_throughput_without_state_ends_at_last_completion` | 通过；无 state 时曲线止于最后完成时间，不产生人工零尾巴 |
| `test_throughput_endpoint_wiring` | 通过；`/api/throughput` 返回 JSON，endpoint 读取 index/state |
| 资源面板 `/api/throughput` smoke | 200；`unit=trials/hour`、`completed_total=2`、末点 `completed=2`、`throughput_per_hour=36.0`；HTML 含 Study throughput 卡片 |
| Headless Chrome + CDP 交互检查 | 通过；截图确认累计完成阶梯线、1h 滚动吞吐线、双 y 轴、图例、全部/最近1h 按钮和提示文本；CDP 鼠标事件验证 wheel span 7200→6000、Shift 框选→1971.5、双击重置→7200；pan 事件保持 span 并切换 manual 模式 |
| TPE 并发全栈验收（临时 categorical adapter + `fake_task`） | 56 个 trial 全部 COMPLETE；51 个不同配置，distinct/completed=0.911（验收线 ≥0.9）；`max_pending=4`、`max_outstanding=8`、`max_running=4`；临时目录运行，未提交该配置 |
| `test_scan_excludes_bash_wrapper_and_self` | 通过；只命中 `python -m orchestrator.run`；`bash -c '...'` 包装和 stop 自身被排除 |
| `test_process_info_has_starttime_and_pgid` | Windows skip（POSIX-only）；Linux 上用 `/proc/<pid>/stat` 验证 starttime/pgid |
| `test_stop_fake_core_and_child` | 通过；`--via-file` 停止假核心，核心和子进程都退出，marker 删除，exit 0 |
| `test_stop_with_config_anchor` | 通过；只给 `--config` 时按配置解析 experiment_root，停止同一 fake core |
| `test_stop_sigterm_graceful` | Windows skip（POSIX-only）；Linux 上验证 SIGTERM 走核心优雅退出 |
| `test_stop_dry_run_does_not_kill` | 通过；输出 core，核心/子进程仍存活，exit 0 |
| `test_stop_idempotent` | 通过；第二次 stop exit 0，输出 `Already stopped` |
| `test_stop_isolation` | 通过；停一个假核心，另一个实验的核心/子进程存活 |
| `test_stop_orphan_child_after_core_killed` | 通过；核心被 SIGKILL 后子进程仍存活，stop 能按 state 清理；提示 marker 残留和 `--force` |
| `test_stop_pid_reuse_refused` | 通过；marker starttime/create_time 不匹配时 exit 2、拒绝 kill，目标进程存活 |
| `test_stop_keep_panels` | 通过；保留面板，核心/子进程停止；随后无 `--keep-panels` 的 stop 关闭面板 |
| `test_stop_keep_panels_without_core_returns_fast` | 通过；只有面板、没有核心时 `--keep-panels` 直接提示已停止并保留面板，不等待 launcher |
| `test_launch_control_hint_contains_commands` | 通过；启动提示含 stop 的 config/root/`--dry-run`，以及 pause 的暂停/status/resume 命令 |
| Windows 实核心 `orchestrator.stop --dry-run` | 通过；列出真实 `orchestrator.run` 核心和当前 trial，未发信号 |
| Windows 实核心 `orchestrator.stop --via-file --yes --wait 10` | 通过；核心 exit 0、state `mode=done`、active-run marker 删除、trial 退出 |
| Windows 实核心 `--keep-panels`（launcher + 真实 resource/HPO 面板，临时端口） | 通过；core/launcher 退出，两个面板存活，`panels.json` 保留，`keep_panels` 被 launcher 消费；随后无 `--keep-panels` 的 stop 关闭面板 |
| Windows 双实验隔离 | 通过；停 experiment A 后 experiment B 核心和 trial 仍在运行 |
| Windows 核心 SIGKILL 后孤儿清理 | 通过；stop 找到 state 中 trial 并停止，异常 marker 提示 `--force` |
| Windows PID 复用伪造 marker | 通过；exit 2，拒绝 kill，目标 sleeper 存活；`--force` 只回退扫描，不杀复用 PID |
| `python -m compileall -q orchestrator examples` | OK |
| `python -c "from orchestrator.config import load_config; load_config('examples/config.example.yaml')"` | 通过；`source.module=examples.fake_search`、`sys_path=[]`、`scheduler.placement_policy=least_loaded` |
| `python -m orchestrator.run --config examples/config.example.yaml` | exit 0；`state.json` 最终 `mode=done`、`target_mode=increment`；无 GPU 时 `scheduler.vram_attribution.mode=unknown`、reason=NVML/GPU unavailable；Windows 上 `host_mem_bytes.source=rss`；结束后 `scheduler.reservations.reservations=[]`；任务目录为 `tasks/trial-XXXXXX/.orchestrator/`；fake 任务在 `experiment_dir/fake_output.txt` 写业务产物。本次 TPE smoke：`max_pending=2`、生效 `max_outstanding=2`；asked=8、completed=6、failed=2（fake 的 intentional failure）；8 个 trial 配置均不同 |
| `python -m orchestrator.run --config examples/config.grid.example.yaml` | 6 个 COMPLETE trial（3 组合 × 2 遍）；`target_mode=source`、`source_total_trials=6`、`ramp_one_per_device=true`；`max_pending=4`、生效 `max_outstanding=4`；再次运行 0 新 trial |
| 网格 + `cold_start.enabled=true`（临时配置） | 6 个 COMPLETE trial；`ramp_one_per_device=false`、`cold_start.active=false`、`per_device=3` |
| active-run 检测（手动） | 第一个 unbounded core 运行中，第二个启动 exit 2，打印 pid/host/heartbeat；停止后 marker 删除 |
| `python -m orchestrator.launch --config <launch-config>` | core + resource panel + optuna-dashboard 均启动；stdout 打印实验路径、面板 URL，以及 stop 和 pause/status/resume 命令提示；core 退出后 launcher 收掉面板；面板日志显示 listening；`--help` epilog 含 stop 和 pause 命令 |
| `GET /` 资源面板 | 200（HTML） |
| `GET /api/overview` | 200（JSON） |
| `GET /api/system?limit=10` | 200（JSON） |
| `optuna-dashboard sqlite:///...` + `GET /` | 302（服务可达；未做浏览器视觉检查） |
| `PRAGMA journal_mode` (Optuna SQLite) | `wal` |
| 停止文件 `<EXPERIMENT_ROOT>/orchestrator/stop` | core 优雅停止；运行中任务 `cancelled`；`mode=done` |
| 排空文件 `<EXPERIMENT_ROOT>/orchestrator/drain` | 停止生成新 trial；队列/运行中任务完成；`cancelled=0`；`mode=done` |
| `node --check`（仪表盘内嵌 JS） | 语法 OK |

说明：fake 示例使用 `increment_trials=6`，最终 completed 可能略少/略多，是 `completed_running` 计数 + 在飞失败导致的目标偏差，不是异常；语义见 [design.md](./design.md) §5.2 和 [TROUBLESHOOTING.md](./TROUBLESHOOTING.md) §2.10。

### 2.1 停止 CLI 实际输出（Windows 实核心，路径/PID 已脱敏）

`--dry-run`：

```text
Stop plan for <EXPERIMENT_ROOT>:
  ROLE                    PID     PGID    STARTTIME  COMMAND
  core                   <PID>        -            -  ...python.exe -m orchestrator.run --c...
  trial[trial-000000]    <PID>        -            -  ...python.exe ...fake_task.py...
```

`--via-file --yes`：

```text
Stop plan for <EXPERIMENT_ROOT>:
  ROLE                    PID     PGID    STARTTIME  COMMAND
  core                   <PID>        -            -  ...python.exe -m orchestrator.run --c...
  trial[trial-000000]    <PID>        -            -  ...python.exe ...fake_task.py...
Wrote stop file: <EXPERIMENT_ROOT>/orchestrator/stop
Stopped.
```

之后 core exit 0，`state.json.mode=done`，`active_run.json` 删除，trial 退出。

`--keep-panels`（launcher + 两个真实面板）：

```text
  core                   <PID>        -            -  ...python.exe -m orchestrator.run --c...
  launcher               <PID>        -            -  ...python.exe -m orchestrator.launch ...
  trial[trial-000000]    <PID>        -            -  ...python.exe ...fake_task.py...
  --keep-panels: leaving 2 panel process(es) running
Wrote keep-panels marker: <EXPERIMENT_ROOT>/orchestrator/keep_panels
  SIGTERM core pid=<PID>
  SIGTERM trial[trial-000000] pid=<PID>
Stopped.
```

之后 launcher 退出，两个面板存活，`panels.json` 保留，`keep_panels` 标记被 launcher 消费；再执行一次不带 `--keep-panels` 的 stop 会关闭两个面板。

**未提供 nvidia-smi 前后对比**：本机无 GPU。真实 GPU 机器上的记录方式已写在 §3「未验证」。

## 3. 未验证 / 假设

### 未验证

- NVIDIA 实卡 NVML 路径（本机无 GPU；代码按 NVML 接口实现）。
- 容器内 Tesla V100 的启动 PID probe、PSS host 实测、device-delta、同卡多任务 self-report 精度、reservation 长时间运行和 7 卡 `least_loaded` 的 14 任务分布验收（只用 fake/FakeGpu 单元测试覆盖逻辑）。
- 昇腾 DCMI/npu-smi 采样（目前只有 `ASCEND_RT_VISIBLE_DEVICES` 接口）。
- Linux cgroup v2 / Windows Job Object 硬隔离。
- 多机、多卡任务、环节级编排。
- Launcher `--detach` / PID 文件（未实现）。
- 30~40 条并发流水线、长时间稳定性、共享宿主外部占用波动。
- `orchestrator.stop` 的 Linux 真实环境验收：`/proc/<pid>/stat` starttime、`killpg` 试次进程组、`bash -c` 包装排除、祖先自保护；本机 Windows 只能跑 psutil/进程树路径，POSIX-only 测试在 Linux 执行，尚未在真实 Linux 容器验证。
- 真实 GPU 环境 `orchestrator.stop --dry-run` / 实际停止 / `nvidia-smi` 前后对比；本机无 GPU，无法提供该记录。执行方式：停止前后各跑一次 `nvidia-smi`，确认目标 core/trial PID 消失且其他实验 PID/显存不受影响。
- 真实 NVML 上的 `device_indices: [0,1,2,5]` 解析（物理索引→UUID/总显存、`CUDA_VISIBLE_DEVICES` 生效、`state.json.system.devices` 只含 4 张卡）；当前用 fake NVML 单元测试覆盖逻辑，本机无 GPU，未跑实卡。
- 容器 PID namespace 隔离下 stop 的可见性（容器内 PID 与宿主不同；stop 应在容器内运行或使用宿主可见 PID）。
- 真实生产 study 的 TPE 重复率统计（验收目标：小规模真实运行 distinct/completed ≥ 0.9，COMPLETE 重复率 ≤ 10%）；synthetic 纯类别空间的离线回放（21 个完成 + 35 次并发 ask，52–53/56 distinct）和全栈 56-trial 运行（0.911）已通过，但不等于生产搜索空间。统计 SQL 见 [TROUBLESHOOTING.md](./TROUBLESHOOTING.md) §2.27。
- 浏览器端资源面板的视觉/交互检查（只验证了 HTTP 与 JS 语法）。
- Windows 进程树清理的极端情况（daemon、权限拒绝）。
- 多目标 Optuna、Postgres/MySQL storage。
- active-run 跨主机场景（当前只验证同机 PID/心跳；hostname 不同主要依赖心跳）。
- 真实流水线的 result.json / cwd / 环境适配（只跑了 fake task）。

### 假设

- 一个 study 只由一个 dispatcher 写；监控数据不写 Optuna 库。
- `host_mem` 默认 `max(5 GiB, 5%)` 未在目标服务器校准。
- 面板仅研发局域网、无鉴权。
- 任务根进程会等待其子进程；不会 daemon 化逃逸。

## 4. 复现方式

```bash
cd <REPO_ROOT>
python -m pip install -r requirements.txt
python -m pytest -q
python -m compileall -q orchestrator examples
python -m orchestrator.run --config examples/config.example.yaml
# 另开终端，先预览再停止
python -m orchestrator.stop --config examples/config.example.yaml --dry-run
```

面板验证（Windows 代理环境）：

```bash
curl.exe --noproxy "*" http://127.0.0.1:<PORT>/api/overview
```

## 5. 更新触发

- 调度/准入/预测/Runner/Monitor 行为变化；
- CLI、配置字段、默认值变化；
- 依赖升级；
- 新硬件/新平台（NVIDIA 实卡、昇腾、Linux cgroup）；
- 新发布/新部署方式。
