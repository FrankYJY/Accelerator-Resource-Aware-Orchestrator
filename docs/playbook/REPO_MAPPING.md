# Playbook ↔ 本仓库对照说明（内部）

> 读者：本仓库维护者 / Agent ｜ 状态：内部桥接说明
> `docs/playbook/README.md` 是通用方法论，不是本仓库 API 契约。对外分享通用 playbook 时，本文件属于内部说明，可按需要不随外部分享。
> 本仓库真实命令、配置、接口和数据布局以 `docs/reference/` 下的权威文档为准。

## 1. 通用术语与本仓库实现

| Playbook 中的通用写法 | 本仓库对应物 | 状态 / 说明 |
|---|---|---|
| `run_trial(config, resources, name)` | `suggest(trial)` 或 `grid()` + `build_task(...) -> TaskSpec`；由 `Runner` 执行 `TaskSpec.command` | 不是同名 API；见 [integration_guide.md](../reference/integration_guide.md) |
| `read_metrics(trial_dir)` | 任务写 `result.json`；监控摘要写 `resource_monitor/summary.json`；终态汇总写 `resource_monitor/index.jsonl` | 字段和文件不同；见 [integration_guide.md](../reference/integration_guide.md) |
| `trial_key(config)` / 配置去重 / 幂等提交 | 当前没有按配置哈希去重；Optuna `ask/tell` 每次生成新 trial；task 目录唯一（`exist_ok=False`）；grid 续跑按终态格子跳过 | **未实现**；不要写成当前能力。见 [design_detailed.md](../reference/design_detailed.md) §4.7/§4.8 |
| `metrics.json` | `result.json`（objectives/status）+ `summary.json` + `index.jsonl` | 概念映射，不是当前文件名 |
| `STATUS` 文件 | `result.json`、`orchestrator/state.json`、`resource_monitor/index.jsonl` | 概念映射 |
| `mode: grid` / `mode: random` / `mode: tpe` | `source.kind: optuna` 或 `source.kind: grid`；Optuna 使用 TPE，startup trials 可提供随机探索 | **没有独立 random source**；见 [HUMAN_USAGE.md](../reference/HUMAN_USAGE.md) |
| `orchestrator.py validate/plan/run` | `python -m orchestrator.run --config <yaml>`、`python -m orchestrator.launch --config <yaml>`、`python -m orchestrator.stop`、`python -m orchestrator.pause` | 命令名不同；**没有 `plan` 子命令** |
| `AGENTS.md` / 文档索引 | [docs/reference/LLM_PROMPT.md](../reference/LLM_PROMPT.md)、[docs/INDEX.md](../INDEX.md)、[docs/HANDOVER.md](../HANDOVER.md) | 路径映射 |
| `resources.gpus` / `max_parallel` | `devices` / `device_indices`；`scheduler.max_running`、`scheduler.max_running_per_device`、`scheduler.vram_reserve_mib`、`host_mem` | 配置字段映射；见 [INSTALL.md](../reference/INSTALL.md) |
| `collect_experiments.py` / xlsx 聚合 | 本仓库没有该脚本；从 `resource_monitor/index.jsonl`、`state.json` 和资源面板读取 | 通用示例；如需 xlsx 需另写聚合器 |
| 有限重试 / 自动重试 | 当前失败任务直接 FAIL，不自动重试；队列不持久化 | **未实现**；见 [integration_guide.md](../reference/integration_guide.md) 和 [design_detailed.md](../reference/design_detailed.md) §15 |
| 远端目录中的 `predictor/` | 本仓库实验根目录实际为 `tasks/`、`resource_monitor/`、`orchestrator/`、`logs/` 和配置的 study DB；`predictor` 是 `orchestrator/predictor/` 模块，不是实验根目录默认产物 | 目录布局需按本仓库改写 |
| 编排器库与业务仓的关系 | 本仓库是独立依赖；业务仓只放 adapter、配置和流水线；不要复制/修改本仓库；`<EXPERIMENT_ROOT>` 独立放置 | 见 [integration_guide.md](../reference/integration_guide.md) §3.1、[INSTALL.md](../reference/INSTALL.md) §2.4 |

## 2. 本仓库当前真实入口

```bash
# Optuna/TPE 或 grid
python -m orchestrator.run --config <CONFIG_PATH>

# core + 资源面板 + HPO 面板
python -m orchestrator.launch --config <CONFIG_PATH>

# 任意终端停止 / 暂停 / 继续
python -m orchestrator.stop --config <CONFIG_PATH> [--dry-run] [--yes] [--keep-panels]
python -m orchestrator.pause --config <CONFIG_PATH> [--status|--resume]

# 只启动资源面板
python -m orchestrator.dashboard.resource --root <EXPERIMENT_ROOT>
```

配置与任务契约：

- 配置字段和注释：[examples/config.example.yaml](../../examples/config.example.yaml)、[examples/config.grid.example.yaml](../../examples/config.grid.example.yaml)
- 适配器与 `result.json` 契约：[integration_guide.md](../reference/integration_guide.md)、[examples/README.md](../../examples/README.md)
- 运行与运维：[HUMAN_USAGE.md](../reference/HUMAN_USAGE.md)
- 设计与语义：[design.md](../reference/design.md)、[design_detailed.md](../reference/design_detailed.md)

## 3. 本仓库当前没有的能力（Playbook 中作为建议/通用做法的部分）

- 按配置哈希的幂等提交 / 同配置自动去重；
- 失败任务自动重试、重启后恢复队列或运行中任务；
- 独立 `random` source 模式；
- `validate` / `plan` CLI 子命令；
- 内置 `collect_experiments.py` / xlsx 聚合器；
- 实验根目录默认 `predictor/` 产物目录；
- `--detach` / PID 文件 launcher。

## 4. 维护约定

- 通用 playbook 只描述方法论；新增/修改本仓库实际行为时，更新 `docs/reference/` 下的权威文档和 `VERIFICATION.md`。
- 如果 playbook 的术语或建议与本仓库能力发生新的冲突，先更新本映射，再考虑是否调整 playbook。
- 对外分享 `docs/playbook/README.md` 时不要附带本内部映射文件；如需要公开对应关系，另行整理脱敏版本。
