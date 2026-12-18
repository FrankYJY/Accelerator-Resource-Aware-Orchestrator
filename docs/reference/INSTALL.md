# 安装与验证

> 读者：部署者 / 管理员 ｜ 状态：当前 ｜ Owner: 项目维护者 ｜ 更新触发：依赖、安装方式、入口命令变化
> 本仓库不发布到 PyPI；`pip install -e .` 只是本地安装选项之一。

## 1. 前置条件

- Python 3.10+
- Windows：Git Bash + conda（推荐）；Linux：容器即可
- 可选：NVIDIA 驱动 + `nvidia-ml-py`（GPU 监控）
- 可选：能 import torch 并初始化 CUDA 的 Python（`monitor.pid_probe` 精确归因；没有则回退）
- 可选：`optuna-dashboard`（HPO 面板）
- 昇腾：当前只有 `ASCEND_RT_VISIBLE_DEVICES` 接口，未实现 DCMI/npu-smi 监控

## 2. 安装方式（三选一）

### 2.1 直接在仓库根目录运行（最轻，推荐内部使用）

```bash
cd <REPO_ROOT>
python -m pip install -r requirements.txt
python -m orchestrator.run --config <CONFIG_PATH>
```

`python -m` 从 `<REPO_ROOT>` 运行时，仓库根目录在 `sys.path` 里，不需要安装本包。

### 2.2 本地 editable 安装

```bash
cd <REPO_ROOT>
python -m pip install -e .
# 之后可用：
orchestrator --config <CONFIG_PATH>
orchestrator-launch --config <CONFIG_PATH>
orchestrator-panel --root <EXPERIMENT_ROOT> --port <PORT>
```

这只把本地源码链接进环境，不涉及 PyPI。

### 2.3 外部适配模块

`source.module` 必须在**核心进程**里可 import。三种方式：

- `source.sys_path: ["../your_project"]`（推荐，相对配置文件）；
- `PYTHONPATH=/path/to/your_project`；
- `pip install -e /path/to/your_project`。

详见 [integration_guide.md](./integration_guide.md)。

### 2.4 推荐部署形态（两仓分离）

本仓库是**通用编排器仓库**，不是业务项目的一部分；接入时不需要修改本仓库源码，也不要把本仓库复制进业务仓。推荐：

```text
<REPO_ROOT>/              # 通用编排器仓库，独立版本管理
<PROJECT_ROOT>/           # 业务代码仓，独立版本管理
  orch_adapter.py         # suggest/grid + build_task
  pipeline/
  configs/exp.yaml
<EXPERIMENT_ROOT>/        # 运行产物（tasks/、resource_monitor/、orchestrator/、DB、logs/）
```

- 在 `<REPO_ROOT>` 运行 `python -m orchestrator.run --config <CONFIG_PATH>`，或用上面任一安装方式把编排器作为独立依赖。
- 业务仓只放适配模块、配置和流水线；升级编排器时不需要改业务仓源码。
- `<EXPERIMENT_ROOT>` 建议放在两个代码仓之外，避免运行产物进入 Git。
- 适配模块通过 `source.sys_path`（推荐，相对配置文件）、`PYTHONPATH` 或独立安装进入核心进程的 `sys.path`；详见 [integration_guide.md](./integration_guide.md) §3.1。

## 3. 配置

Optuna/TPE 使用 `examples/config.example.yaml`（适配器示例 `examples/fake_search.py`）；网格模式使用 `examples/config.grid.example.yaml`（适配器示例 `examples/fake_grid.py`）：

```bash
# Optuna/TPE
cp examples/config.example.yaml <CONFIG_PATH>

# 网格 n 遍
cp examples/config.grid.example.yaml <CONFIG_PATH>
```

Optuna/TPE 至少修改：

- `experiment_root`：实验输出根目录（任务、监控、SQLite、日志）；
- `study.storage` / `study.name` / `study.direction`；
- `base_dir`（相对路径基准；null = 配置文件目录）；
- `source.module` / `suggest` / `build_task` / `family` / `config_format` / `sys_path`；
- `scheduler.placement_policy`：`least_loaded`（默认）/ `best_fit` / `first_fit` / `round_robin` / `by_utilization`；
- `scheduler.vram_reserve_mib`：每卡固定外部显存余量；`host_mem.reserve` 是 host 外部/保留余量；
- `scheduler.max_running` / `max_running_per_device`：全局/每卡并发上限；null = 不限；
- `device_indices`：只使用部分物理 GPU，例如 `[0, 1, 2, 5]`；启动时用 NVML 解析 UUID/总显存，需要 GPU 监控可用。与 `devices` 互斥；
- `devices`：手写设备列表（UUID/容量/名称），适合非默认设备或需要覆盖属性；null = 自动检测全部；
- `max_pending` / `max_outstanding`：队列深度 / queued + running 总数上限；`max_outstanding: null` 时回退为 `max_pending`，也会成为实际在飞任务上限。TPE 并发 ask 时用它限制未完成 trial，避免重复采样；
- `monitor.pid_probe`：启动前 PID 精确归因探针；`python` 需能 import torch 并初始化 CUDA；不可用时自动回退；
- `target_trials`（study 累计）/ `increment_trials`（本次增量），最多一个非 null；两个 null = 无上限；
- `count_mode` / `max_asked`；
- `min_start_interval_s`（两次任务启动的全局最小间隔；0=不限制）；
- `cold_start.per_device`；
- `host_mem`（按机器校准）；
- `dashboard`（端口、是否启用）。

网格模式额外修改：`source.kind=grid`、`source.grid`、`source.replicates`；不需要 `source.suggest`；`target_trials`/`increment_trials` 留空；默认 ramp，设置 `cold_start.enabled=true` 且 `per_device>0` 可改用 K 轮冷启动。

字段枚举/范围见两个配置文件的注释；`orchestrator.config.validate()` 会拒绝明显非法值。

启动前会运行 `monitor.pid_probe`；探针匹配后任务显存优先按进程树 PID 求和。探针不可用或任务没有匹配 PID 时，回退到任务自报 / 整卡 delta；同卡多任务或任务自身多 GPU 进程时，任务可在结束前写 `ORCH_SELF_REPORT_PATH` 指向的 `self_report.json`（`{"peak_vram": bytes}`）。不写也能运行；无法归因时记 unknown，不写 0。

任务启动时按预测峰值加入 reservation，任务结束/失败/取消后释放；调度同时检查 reservation 计划和当前实际资源安全线。host 内存优先 PSS，PSS 不可用回退 RSS；预测器默认值保持不变，部署方应按自己的任务校准 `predictor.default_host_mib`。

同一 `experiment_root` 同时只能跑一个 core；启动会检查 `orchestrator/active_run.json`，发现活跃进程会报错退出。PID 活着但心跳过期时默认拒绝，确认后可加 `--force` 接管。

## 4. 验证

```bash
# 1) 单元/集成测试
python -m pytest -q
# 期望：120 passed；Windows 另有 2 个 POSIX-only skip（以当前代码为准）

# 2) 语法编译
python -m compileall -q orchestrator examples

# 3) fake 示例（Optuna + Runner + Monitor）
python -m orchestrator.run --config examples/config.example.yaml
# 期望：<REPO_ROOT>/runs/demo/ 下出现 optuna.db、state.json、index.jsonl、
# system.jsonl、tasks/trial-XXXXXX/.orchestrator/result.json
# state.json 的 mode 最终为 done；active_run.json 被删除

# 3b) 任意终端停止（另开终端；--dry-run 只预览）
python -m orchestrator.stop --config examples/config.example.yaml --dry-run
# 期望：列出 core/试次/面板，不杀；退出码 0

# 3c) 暂停/继续（运行中 core 才有效）
python -m orchestrator.pause --config examples/config.example.yaml --status
python -m orchestrator.pause --config examples/config.example.yaml
python -m orchestrator.pause --config examples/config.example.yaml --resume
# 期望：pause 后 state.json mode=paused；resume 后继续生成/启动

# 4) 网格模式示例（3 组合 × 2 遍 = 6 个 trial）
python -m orchestrator.run --config examples/config.grid.example.yaml
# 期望：state.json 的 target_mode=source、source_total_trials=6、
# scheduler.ramp_one_per_device=true；study 里 6 个 COMPLETE trial

# 5) 面板（可选）
python -m orchestrator.launch --config examples/config.example.yaml
# 资源面板：http://<HOST>:<PORT>/api/overview
# Study throughput：http://<HOST>:<PORT>/api/throughput?window_s=3600
# HPO 面板：optuna-dashboard 读取同一个 SQLite
```

Windows 下如果本机有 HTTP 代理，`curl` 访问 127.0.0.1 需要 `--noproxy "*"`。

**未验证项**（见 [VERIFICATION.md](./VERIFICATION.md)）：

- NVIDIA 实卡 NVML 路径（本机无 GPU）；
- 昇腾 DCMI/npu-smi；
- cgroup / Job Object；
- 多机、多卡任务、环节级编排；
- Linux `/proc/<pid>/stat` starttime + `killpg` 的真实环境停止（本机 Windows；POSIX-only 测试在 Linux 执行）；
- Launcher `--detach`。

## 5. 移动安装

- 本仓库没有全局服务/系统服务；移动目录后，改：
  - `experiment_root`；
  - `source.sys_path`（如用相对路径）；
  - 启动命令中的 `<REPO_ROOT>` / `<CONFIG_PATH>`；
- 任务命令里尽量使用绝对路径；相对路径相对 `TaskSpec.cwd` / `workdir`。
- 面板是只读消费者，移动后重新指向新的实验根目录即可。

## 6. 升级

```bash
git pull
python -m pip install -r requirements.txt
python -m pytest -q
python -m orchestrator.run --config examples/config.example.yaml   # 冒烟
```

配置 schema 变化时，按 `examples/config.example.yaml` 对照更新；`validate()` 会给出字段错误。

## 7. 卸载 / 清理

```bash
python -m pip uninstall accelerator-resource-aware-orchestrator   # 如果做过 editable 安装
rm -rf <EXPERIMENT_ROOT>                                          # 确认没有需要的实验数据
```

`runs/`、`*.db`、`*.db-wal`、`*.db-shm` 已在 `.gitignore` 中；不要把它们提交。

## 8. 限制

单卡任务、单 dispatcher、单机；没有每任务 conda 隔离、自动重试、重启队列恢复、多目标配置。完整列表见 [design_detailed.md](./design_detailed.md) §15 和 [TROUBLESHOOTING.md](./TROUBLESHOOTING.md)。
