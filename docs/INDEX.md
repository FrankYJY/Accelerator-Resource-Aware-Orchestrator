# 文档索引

> Owner: 项目维护者 ｜ 最后复核：2026-12-18 ｜ 更新触发：行为、CLI、配置、依赖、硬件或发布方式变化
> Canonical language: 简体中文（README 仅有英文标题，不维护英文镜像）
> 发布范围：内部仓库 / 研发局域网；不发布到 PyPI，不把本机端口、路径、GPU UUID 写入通用文档。

## 项目简介

- 项目：Accelerator-Resource-Aware-Orchestrator
- 一句话：单机、单卡任务的资源感知编排器；Optuna/网格产任务，FIFO + 峰值 reservation 调度，Runner 子进程执行，PSS/VRAM 监控、预测、可选面板。
- 运行：Python 3.10+；Windows（Git Bash + conda）/ Linux 容器；NVIDIA 监控可选；昇腾目前只有 env 接口。
- 入口：`python -m orchestrator.run`、`python -m orchestrator.launch`、`python -m orchestrator.stop`、`python -m orchestrator.pause`、`python -m orchestrator.dashboard.resource`
- 数据：`runs/`（已忽略）、Optuna SQLite、`resource_monitor/*.jsonl`、`orchestrator/state.json`
- 主要失败模式：见 [TROUBLESHOOTING.md](./reference/TROUBLESHOOTING.md)
- 验证记录：见 [VERIFICATION.md](./reference/VERIFICATION.md)
- 外部调用者接入：见 [integration_guide.md](./reference/integration_guide.md)
- Agent 操作边界：见 [LLM_PROMPT.md](./reference/LLM_PROMPT.md)

## 文档分区

```text
docs/
  INDEX.md                 # 本索引
  HANDOVER.md              # 当前交接入口
  reference/               # 本仓库权威文档（契约/运维/设计/验证）
  playbook/                # 通用方法论/使用场景（非本仓库契约）
```

## 权威参考文档（`reference/`）

本仓库的命令、配置、接口、状态和数据语义以这一组文档为准。

| 文档 | 读者 | 回答的问题 | 状态 | 更新触发 |
|---|---|---|---|---|
| [README.md](../README.md) | 所有人 | 这是什么、怎么第一次跑通 | 当前 | 入口/快速开始变化 |
| [INSTALL.md](./reference/INSTALL.md) | 部署者/管理员 | 依赖、安装、配置、验证、移动、卸载 | 当前 | 依赖/安装方式变化 |
| [HUMAN_USAGE.md](./reference/HUMAN_USAGE.md) | 操作者 | 怎么启动、观察、暂停、停止、恢复 | 当前 | 命令/状态文件/面板变化 |
| [integration_guide.md](./reference/integration_guide.md) | 外部接入者 | 怎么提供 `suggest` 或 `grid` + `build_task`、适配流水线 | 当前 | 契约/配置变化 |
| [demand.md](./reference/demand.md) | 维护者 | 需求和边界（基线） | 基线 | 需求变化 |
| [design.md](./reference/design.md) | 维护者 | 已确认的设计决策 | 当前 | 设计变化 |
| [design_detailed.md](./reference/design_detailed.md) | 维护者 | 为什么这样设计、否定方案、未来演进 | 当前 | 设计/实现变化 |
| [TROUBLESHOOTING.md](./reference/TROUBLESHOOTING.md) | 操作者/维护者 | 出问题怎么诊断和恢复 | 当前 | 新故障/支持问题 |
| [VERIFICATION.md](./reference/VERIFICATION.md) | 维护者/评审者 | 哪些命令跑过、结果、哪些未验证 | 当前 | 发布/行为变化 |
| [LLM_PROMPT.md](./reference/LLM_PROMPT.md) | Agent | 能做什么、禁止什么、何时停止 | 当前 | 操作规则变化 |
| [HANDOVER.md](./HANDOVER.md) | 接手 Agent | 当前交接状态、关键决策、未验证项、下一步 | 当前 | 下一次交接 |
| [../examples/README.md](../examples/README.md) | 外部接入者 | 两种使用方式、最小实现清单、环境变量、result 契约 | 当前 | 接入契约变化 |
| [../examples/fake_search.py](../examples/fake_search.py) | 外部接入者 | Optuna/TPE 适配器示例（`suggest` + `build_task`） | 当前 | Optuna 接入契约变化 |
| [../examples/fake_grid.py](../examples/fake_grid.py) | 外部接入者 | 网格适配器示例（`grid` + `build_task`） | 当前 | 网格接入契约变化 |
| [../examples/config.example.yaml](../examples/config.example.yaml) | 操作者 | Optuna/TPE 配置字段、枚举、范围 | 当前 | 配置 schema 变化 |
| [../examples/config.grid.example.yaml](../examples/config.grid.example.yaml) | 操作者 | 网格模式配置 | 当前 | 网格 source/config 变化 |

## 通用方法论（`playbook/`，非契约）

这一组是跨项目的实验方法/使用场景经验，**不是本仓库的接口或配置契约**；文中通用术语和示意命令不保证当前仓库已实现。

| 文档 | 读者 | 回答的问题 | 状态 | 更新触发 |
|---|---|---|---|---|
| [playbook/README.md](./playbook/README.md) | 研发同学 / 跨项目规划者 | 怎么评估项目成熟度、设计批量实验、组织 search/聚合/Agent 分析 | 通用参考 | 方法论/场景变化 |
| [playbook/REPO_MAPPING.md](./playbook/REPO_MAPPING.md) | 本仓库维护者 / Agent | 通用术语与本仓库实际命令、配置、接口的对应关系及未实现项 | 内部桥接 | 本仓库能力或 playbook 变化 |

## 为什么没有这些文档

| 文档 | 当前不建的原因 | 何时补 |
|---|---|---|
| `PUBLISHING.md` | 内部仓库、研发局域网、不发布 PyPI | 需要对外共享/发布包时 |
| `THIRD_PARTY.md` | 仅依赖第三方库，不重新分发第三方代码/二进制；依赖清单在 `pyproject.toml`/`requirements.txt` | 打包分发第三方内容时 |
| `TRANSLATIONS.md` | 简体中文是唯一维护语言 | 需要维护英文/其他语言镜像时 |
| `docs/local/` 实际部署文档 | 本机端口/路径/GPU UUID 属于配置或本机事实 | 需要记录具体部署时（不要提交/共享） |

## 文档规则

- 每篇文档必须有**读者**和**任务**；没有就不写。
- 命令、路径、状态必须来自代码/测试/实际运行；未验证的标 `UNVERIFIED`。
- 通用文档用占位符：`<REPO_ROOT>`、`<PROJECT_ROOT>`、`<EXPERIMENT_ROOT>`、`<CONFIG_PATH>`、`<ADAPTER_MODULE>`、`<HOST>`、`<PORT>`、`<DEVICE_ID>`、`<ENV_NAME>`、`<PYTHON>`。
- 机器相关值（真实端口、内网地址、GPU UUID、绝对路径）放配置或本机笔记，不写进通用文档。
- 失败模式与恢复是一等公民：新故障先补 [TROUBLESHOOTING.md](./reference/TROUBLESHOOTING.md)。
- 行为/配置/依赖变化时，同步更新 VERIFICATION 和相关文档；不要只改代码。
- 通用方法论放 `playbook/`，与 `reference/` 的权威契约分开；不要用 playbook 覆盖本仓库实际语义。
- 先扩展最近的文档，不为一段话新建文件。
