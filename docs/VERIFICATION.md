# 验证记录

> 读者：维护者 / 评审者 ｜ 状态：当前 ｜ Owner: 项目维护者 ｜ 更新触发：代码、行为、依赖、硬件或配置变化
> 最近验证：2026-10-30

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
| `python -m pytest -q` | 21 passed |
| `python -m compileall -q orchestrator examples` | OK |
| `python -c "from orchestrator.config import load_config; load_config('examples/config.example.yaml')"` | 通过；`source.module=examples.fake_search`、`sys_path=[]` |
| `python -m orchestrator.run --config examples/config.example.yaml` | exit 0；`state.json` 最终 `mode=done`；`counts={asked:7, queued:0, running:0, completed:5, failed:2, skipped:0, cancelled:0}` |
| `python -m orchestrator.launch --config <launch-config>` | core + resource panel + optuna-dashboard 均启动；core 退出后 launcher 收掉面板；面板日志显示 listening |
| `GET /` 资源面板 | 200（HTML） |
| `GET /api/overview` | 200（JSON） |
| `GET /api/system?limit=10` | 200（JSON） |
| `optuna-dashboard sqlite:///...` + `GET /` | 302（服务可达；未做浏览器视觉检查） |
| `PRAGMA journal_mode` (Optuna SQLite) | `wal` |
| 停止文件 `<EXPERIMENT_ROOT>/orchestrator/stop` | core 优雅停止；运行中任务 `cancelled`；`mode=done` |
| `node --check`（仪表盘内嵌 JS） | 语法 OK |

说明：fake 示例 `target_trials=6` 时最终 completed=5、failed=2，是 `completed_running` 计数 + 在飞失败导致的目标偏差，不是异常；语义见 [design.md](./design.md) §5.2 和 [TROUBLESHOOTING.md](./TROUBLESHOOTING.md) §2.10。

## 3. 未验证 / 假设

### 未验证

- NVIDIA 实卡 NVML 路径（本机无 GPU；代码按 NVML 接口实现）。
- 昇腾 DCMI/npu-smi 采样（目前只有 `ASCEND_RT_VISIBLE_DEVICES` 接口）。
- Linux cgroup v2 / Windows Job Object 硬隔离。
- 多机、多卡任务、环节级编排。
- Launcher `--detach` / PID 文件（未实现）。
- 30~40 条并发流水线、长时间稳定性、共享宿主外部占用波动。
- 浏览器端资源面板的视觉/交互检查（只验证了 HTTP 与 JS 语法）。
- Windows 进程树清理的极端情况（daemon、权限拒绝）。
- 多目标 Optuna、Postgres/MySQL storage。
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
