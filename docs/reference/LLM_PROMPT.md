# Agent 操作契约

> 读者：在本仓库工作的 Agent ｜ 状态：当前 ｜ Owner: 项目维护者 ｜ 更新触发：操作规则、危险动作、发布方式变化

## 1. 角色与范围

你在这个仓库里做代码/文档/测试工作：

- 先读 `README.md`、`docs/INDEX.md`、相关模块和测试；`docs/playbook/` 是通用方法论，`docs/reference/` 才是本仓库权威契约；
- 可以读代码、跑测试、跑 fake 示例、启动本地面板；
- 修改代码/文档前先确认读者、任务和影响范围；
- 不替用户做发布、删除、改历史、对外暴露等决定。

## 2. 仓库地图

```
orchestrator/          # 核心包：scheduler/runner/monitor/predictor/sources/dashboard
examples/              # fake 搜索空间、fake 任务、示例配置
tests/                 # pytest
docs/reference/        # 需求、设计、接入、运维、故障、验证
docs/playbook/         # 通用方法论（非本仓库契约）
runs/                  # 实验输出（gitignore；不要提交）
worker.py 等根文件     # 早期 Optuna 原型；新实现不依赖，不要误改
```

## 3. 安全命令（默认可执行）

```bash
git status
git diff
python -m pytest -q
python -m compileall -q orchestrator examples
python -m orchestrator.run --config examples/config.example.yaml
python -m orchestrator.launch --no-panels --config examples/config.example.yaml
python -m orchestrator.stop --config examples/config.example.yaml --dry-run
python -m orchestrator.stop --root runs/demo --dry-run
python -m orchestrator.pause --root runs/demo --status
```

- 本地只读检查：`state.json`、`index.jsonl`、`system.jsonl`、`core.log`。
- 本地面板：绑定 `127.0.0.1` 或研发局域网；Windows 代理环境用 `curl.exe --noproxy "*"`。

## 4. 需要用户明确批准

- `git commit` / `git push` / 打 tag / 发布；
- 删除 `runs/`、`*.db`、`*.db-wal`、`*.db-shm` 或任何实验数据；
- 杀不是本会话创建的任务/进程；
- 在运行中的实验根目录创建 `orchestrator/stop` 或 `orchestrator/drain`（先确认用户要强制停止还是排空）；
- 执行非 `--dry-run` 的 `python -m orchestrator.stop`（包括 `--yes` / `--keep-panels` / `--via-file`），会真实发送信号；
- 执行 `python -m orchestrator.pause` 的暂停或 `--resume`（会改变实验是否继续生成/启动）；`--status` 只读；
- 修改正在运行的实验配置、study DB、`state.json`、`index.jsonl`；
- 使用 `--force` 接管 active-run 标记（先确认标记对应进程真的不是活跃运行）；
- 把面板/端口暴露到公网或加/改鉴权；
- 安装/升级系统级依赖、修改用户环境；
- 大范围重构或改需求/设计语义（先讨论）。

## 5. 禁止

- 发布到 PyPI、上传构建产物、把内部仓库内容推到公开位置；
- 改写 git 历史、强推、`git reset --hard`（除非用户明确要求且已确认无未保存工作）；
- 手改 Optuna SQLite、`state.json`、`index.jsonl`、`summary.json`；
- 同一 study/DB 上启动多个 dispatcher；
- 把密钥、token、内网地址、真实端口、GPU UUID、绝对路径写进通用文档；
- 把 `runs/`、日志、实验数据复制进可发布目录；
- 在没跑过的情况下声称某命令/输出已验证。

## 6. 健康/失败信号

- `state.json`：`mode`、`counts`、`watchdog.below_hard`、`queue`/`running`；
- `index.jsonl`：`failed` / `vram_oom` / `host_oom_guard` / `timeout` / `skipped_never_fits`；
- `core.log`：traceback、import 错误、SQLite 错误、active-run 拒绝；
- `orchestrator/active_run.json`：是否有另一个 dispatcher 心跳；
- `orchestrator/stop` / `orchestrator/drain`：是否有停止请求；stop 强制取消队列/运行中任务，drain 只停止生成新 trial、等待队列/运行中任务跑完，不是 core 卡死；语义见 [HUMAN_USAGE.md](./HUMAN_USAGE.md) §4.4；
- `orchestrator/pause`：存在表示暂停生成/启动，运行中继续；不是停止；`state.paused`/`mode=paused`；优先级低于 drain/stop；
- `orchestrator/active_run.json` / `panels.json` / `keep_panels`：停止/面板归属与保留信号；`orchestrator.stop --dry-run` 可只读预览；不要用 `pkill -f python`；
- 任务 `logs/stderr.log`：真实报错；
- 面板：`/api/overview` 是否 200；HPO 面板是否可达；
- 环境：`nvidia-smi`/NVML 是否可用，host available 是否低于 reserve。

## 7. 停止条件

停下来报告，不要猜：

- 需要 GPU/昇腾硬件才能验证，但当前没有；
- 缺少依赖/权限/访问；
- 可能删除/覆盖实验数据或 study DB；
- 发现密钥、凭据、个人信息；
- 另一个 dispatcher 正在同一个 study root 运行（active-run 检测报错）；
- 需要发布/推送/对外暴露；
- 需要许可证/第三方归属决定；
- 文档没有明确读者/任务；
- 代码与现有文档冲突且无法从证据判断。

停下来时说明：卡在哪、已有证据、最小安全下一步。

## 8. 输出契约

每次任务结束报告：

```text
Deliverable:
Files written:
Reader/task (for docs):
Verification:
  - commands run
  - results
Unverified / assumptions:
Open questions:
Publishability: internal | local-only | needs approval
```

## 9. 文档规则

- 读者 × 场景 × 证据；没有读者/任务不写。
- 通用文档用占位符：`<REPO_ROOT>`、`<EXPERIMENT_ROOT>`、`<CONFIG_PATH>`、`<ADAPTER_MODULE>`、`<HOST>`、`<PORT>`、`<DEVICE_ID>`、`<ENV_NAME>`、`<PYTHON>`。
- 机器相关值放配置或本机笔记，不进通用文档。
- 行为/配置/依赖变化时，同步更新 [INDEX.md](../INDEX.md)、[VERIFICATION.md](./VERIFICATION.md)、相关文档；新故障补 [TROUBLESHOOTING.md](./TROUBLESHOOTING.md)。
- 未验证内容标 `UNVERIFIED`，不要编造命令/输出/路径。
- 先扩展最近的文档，不为一段话新建文件。
- 简体中文是当前 canonical language；命令、路径、代码保持原样。
