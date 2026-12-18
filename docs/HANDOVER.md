# Agent 交接说明

> 读者：接手本仓库的 Agent ｜ 状态：当前交接快照 ｜ 更新触发：下一次阶段性交接
> 长期设计以 [INDEX.md](./INDEX.md)、[design.md](./reference/design.md)、[design_detailed.md](./reference/design_detailed.md)、[VERIFICATION.md](./reference/VERIFICATION.md) 为准；本文件只记录“现在接手需要知道什么”。

## 1. 一分钟接手

- 仓库：Accelerator-Resource-Aware-Orchestrator；分支 `main`。
- 最新提交：以 `git log -1` 为准；交接提交包含 Study throughput 面板、文档重组和本文件。
- 本机开发环境：Windows 10、无 GPU、无 WSL；真实 Linux/GPU 结论仍未验证。
- 先读：`docs/INDEX.md`、`README.md`、`docs/reference/VERIFICATION.md`、`docs/reference/TROUBLESHOOTING.md`、`docs/reference/LLM_PROMPT.md`。
- 通用方法与使用场景（非本仓库契约）：`docs/playbook/README.md`；本仓库对照见 `docs/playbook/REPO_MAPPING.md`。
- 不要 `git push`；用户自己上库。提交前需要用户明确说“提交”。
- 不要用 `pkill -f python` 或全局模糊匹配杀进程。

最常用的验证命令：

```bash
python -m pytest -q
python -m compileall -q orchestrator examples
```

交接时结果：**120 passed, 2 skipped**（Windows；2 个 POSIX-only 用例跳过）。

## 2. 当前实现与最近改动

### 2.1 核心能力

- 单机、单卡任务、一卡多任务；NVIDIA/CPU 可用，昇腾只有 env 接口。
- FIFO + 队首预留 + `ResourceLedger` 峰值 reservation；冷启动 force admission；全局/每卡并发上限。
- Runner 子进程 + 独立 session + 进程树清理 + host 内存看门狗。
- 监控：PSS/cgroup 优先、RSS 回退；VRAM 启动 PID probe、per-PID/self-report/device-delta/unknown 优先级。
- Optuna/TPE 与 grid n 遍两种 source。
- 停止/排空/暂停：`stop`、`drain`、`pause` 文件；另有 `orchestrator.stop`、`orchestrator.pause` CLI。
- 资源面板（FastAPI + 原生 canvas，无外网 CDN）；HPO 面板为 optuna-dashboard。
- 资源面板新增 Study throughput（累计完成 + 1h 滚动 trials/hour）。

### 2.2 交接前的最近提交

```text
8a0db84 Add pause/resume generation and launch hints
035a1b3 Add device_indices for selecting a GPU subset
47c74e6 Add detached stop CLI with process-group cleanup
0d3b94c Limit outstanding TPE trials and enable constant liar
4c6cf59 Add drain file for graceful generation shutdown
bbc0363 Add global and per-device running caps
68c3093 Add reservation ledger and trustworthy resource accounting
bed3568 Add startup PID probe for per-PID VRAM attribution
```

### 2.3 已实现的关键语义（不要改错）

- **stop**：取消队列/运行中任务，产生 `cancelled`，core 退出。
- **drain**：只停止生成新 trial，队列/运行中任务继续跑完，不产生 `cancelled`，core 退出。
- **pause**：不 ask 新 trial、不启动队列任务；运行中继续；文件不自动删除，重启后仍暂停；恢复用 `--resume`/删文件。优先级 `stop > drain > pause`。
- **grid 续跑**：COMPLETE/FAIL/PRUNED/CANCELLED 都算已覆盖；被 stop 打断的格子不会自动重试，要重试需换新的 `study.name` + `storage` + `experiment_root`。
- **TPE 并发**：`TPESampler(constant_liar=True)`；`max_outstanding` 限制 queued+running，`null` 回退 `max_pending`。
- **device_indices**：如 `[0,1,2,5]`，启动时通过 NVML 解析 UUID/总显存，只调度这些卡；与 `devices` 互斥；NVML 不可用/索引错误启动失败，不静默回退。
- **目标计数**：`completed_running` 可能略超目标（在飞任务）；不要把最终 completed 比 target 多当成 pause/调度 bug。
- **crash/重启**：旧 RUNNING 标 FAIL；队列/在飞任务不恢复；这是 study 级续跑，不是任务级 checkpoint。

### 2.4 本次交接新增的吞吐量面板（随交接提交）

文件：

- `orchestrator/dashboard/resource/throughput.py`（新）
- `orchestrator/dashboard/resource/app.py`
- `tests/test_throughput.py`（新）
- README/HUMAN_USAGE/INSTALL/TROUBLESHOOTING/design/design_detailed/VERIFICATION/INDEX

行为：

- 新接口 `GET /api/throughput?window_s=3600&max_points=600`。
- 数据来自 `resource_monitor/index.jsonl`，只统计 `status == "succeeded"`，用 `ended_at`。
- 累计完成阶梯线 + 1h 滚动吞吐量（trials/hour）；x 轴墙钟时间。
- 首窗口按实际 elapsed 计算；`state.json` 缺失时止于最后完成时间。
- 前端原生 canvas：滚轮缩放、拖动平移、Shift+拖动框选、双击重置、hover tooltip、全部/最近1h 按钮。
- 服务端按 index mtime/size 缓存解析结果。

已验证：`tests/test_throughput.py`、`/api/throughput` smoke、Headless Chrome 截图、CDP 鼠标事件（wheel/框选/双击重置）。

### 2.5 文档重组（2026-12-18）

- 原有仓库级权威文档移至 `docs/reference/`；`docs/INDEX.md` 和本文件保留在 `docs/` 根目录作为入口。
- 新增 `docs/playbook/README.md`：通用方法论/使用场景，**不是本仓库 API 契约**，已按对外分享版脱敏并保持匿名。
- 新增 `docs/playbook/REPO_MAPPING.md`：内部对照表，说明通用术语与本仓库真实命令/配置/接口的对应关系及未实现项。
- `docs/playbook/images/` 存配图，`docs/playbook/make_figures.py` 可选重建配图（需 matplotlib + 中文字体，不是运行时依赖）。
- 阅读顺序：`docs/INDEX.md` → `docs/reference/`（本仓库契约/运维）→ `docs/playbook/`（方法论）→ `REPO_MAPPING.md`（差异对照）。

## 3. 代码地图

```text
orchestrator/
  config.py                 # 配置、校验、device_indices
  run.py                    # core 入口、build_devices、PID probe、signal
  launch.py                 # core+面板 supervisor、panels.json、控制提示
  pause.py                  # pause/resume/status CLI
  stop.py                   # 任意终端停止 CLI
  processes.py              # /proc、进程组、PID starttime、后代/命令匹配
  active_run.py             # active-run 租约、pgid/starttime
  scheduler/dispatcher.py   # 调度、pause/drain/stop、state
  scheduler/reservation.py  # reservation ledger
  runner/runner.py          # 子进程、独立 session、pgid/starttime、监控
  monitor/                  # PSS/RSS、NVML、PID probe、system monitor
  predictor/history.py      # measured/unknown 历史、删失下界
  sources/                  # optuna / grid / fake
  dashboard/resource/       # FastAPI 只读面板；app.py + throughput.py
tests/                      # 120 passed, 2 skipped（Windows）
docs/reference/             # 权威文档：设计、运维、故障、验证
docs/playbook/              # 通用方法论（对外分享版）+ 内部映射
```

## 4. 用户偏好与协作约束

- 文档用简体中文；命令/路径/代码保持原样。
- 设计尽量精简；没有明确必要不要引入新依赖、抽象或服务。
- 用户通常自己 `git push`；Agent 只在用户明确说“提交”时本地 commit。
- 用户重视证据：没跑过的命令/硬件结论标未验证，不编造输出。
- 不要用 `pkill -f python`；停止用 `orchestrator.stop`。
- 修改运行中实验的配置/study DB/state/index 前必须确认。
- 面板无鉴权，只允许研发局域网，不要暴露公网。
- 通用文档用占位符，不写本机绝对路径/真实端口/GPU UUID。
- 用户经常先讨论设计再实现；不确定时先说明取舍。

## 5. 已验证 / 未验证

已在本机验证：

- 全部单元/集成/配置测试；Windows 实核心 stop/pause smoke；双实验隔离；孤儿清理；PID 复用拒绝；真实 launcher + 面板 keep-panels。
- 资源面板 `/api/throughput` smoke；Headless Chrome 渲染截图；CDP wheel/框选/双击交互。
- `atomic_write_json` 在 Windows 并发读下的 PermissionError 重试。

仍未在真实硬件验证：

- NVIDIA 实卡 NVML/PID probe/PSS/device-delta/同卡多任务 self-report。
- Linux `/proc/<pid>/stat` starttime + `killpg` 试次进程组、bash 包装排除、祖先自保护的实机路径。
- `device_indices: [0,1,2,5]` 的实卡解析、`CUDA_VISIBLE_DEVICES` 与 `state.json.system.devices`。
- `orchestrator.stop` 真实停止前后的 `nvidia-smi` 对比（本机无 GPU）。
- 容器 PID namespace、30~40 条并发流水线长时间稳定性。
- 浏览器端 throughput 图表的长时间/大数据量表现（已用 2h synthetic 数据验证渲染和交互）。

详见 `docs/reference/VERIFICATION.md` §3。

## 6. 下一步建议

1. 用户 push 后，在另一台机器 clone/pull `main`；本交接提交已包含吞吐量面板。
2. 在目标 Linux/GPU 机器上重新跑 `pytest -q`，确认 POSIX-only 用例通过。
3. 用真实 4 卡子集验证 `device_indices: [0,1,2,5]`，检查 `state.json.system.devices` 只有 4 张卡、任务内部是 `cuda:0`。
4. 用真实 `orchestrator.stop --dry-run`、实际停止、`nvidia-smi` 前后对比，记录 PID/显存变化。
5. 打开资源面板，检查 throughput 的 1h 滚动、缩放/平移/框选/hover；长时间实验观察 index 解析性能。
6. 如需继续开发，先看 `docs/reference/design.md` §8.3（pause）和 `docs/reference/design_detailed.md` §4.8/§4.9；不要破坏现有 CLI/stop/pause/drain 语义。

## 7. 交接检查清单

- [ ] 工作区已提交（含 throughput 新文件）
- [ ] `python -m pytest -q`：120 passed, 2 skipped（Windows）
- [ ] `python -m compileall -q orchestrator examples`：OK
- [ ] `node --check` 内嵌 dashboard JS：OK
- [ ] 目标机器真实 Linux/GPU 验证已完成或明确标注未验证
- [ ] 没有未说明的密钥、真实端口、GPU UUID、本机路径写入通用文档
