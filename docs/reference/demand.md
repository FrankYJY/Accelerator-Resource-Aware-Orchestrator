# 需求

> 读者：维护者 ｜ 状态：基线 ｜ Owner: 项目维护者 ｜ 更新触发：需求或边界变化

## 运行环境

- Windows（NVIDIA，Git Bash + conda）；Linux 容器（NVIDIA / 昇腾）。
- 单机；未来多机、多卡任务、环节级编排，当前不做。
- 单任务占一张卡；允许一张卡同时跑多个任务。
- Python 环境按需安装，不固定版本。
- 路径：`base_dir` 为相对路径基准（null = 配置文件目录）；`<experiment_root>/tasks/<task_id>/` 是任务实验目录，`.orchestrator/` 放元数据/result/monitor。

## 任务

- 任务是一个子进程命令（sh 或 python），内部可以是多环节流水线，可再起子进程。
- 输入：独立输出目录、配置、设备（由环境变量给出）、result 路径。
- 输出：`result.json`（objectives / status）及任务自己的产物。
- 调度器不改任务参数；只决定何时、放哪张卡、是否跳过。

## 调度目标

- 持续生成任务，尽量用满 CPU / 内存 / 显存 / 算力；目标实验数允许因并发略超。
- 优先级按生成顺序 FIFO；不预测任务时长。
- 大任务不因小任务插队而饿死：队首预留 + 其他卡回填。
- “放不下就跳过”只用于空载也放不下；能等则等。
- 目标：`target_trials`（study 累计）/ `increment_trials`（本次增量）最多一个非 null；两个 null = 无上限，手动停。
- 可选全局 `max_running` / 每卡 `max_running_per_device` 并发上限；超限只等待，不驱逐运行中任务。

## 资源与监控

- 资源：host CPU、host 内存、每卡显存、GPU 利用率；带宽只观测，不做准入。
- host 内存优先 PSS/cgroup，RSS 仅回退；记录 `host_known`/`host_source`，未知不能冒充实测。
- 启动前用短 CUDA 进程做 PID 探针；探针 PID 与 NVML PID 匹配后，任务级显存优先按进程树 PID 求和。
- 任务级显存回退：整卡 used 增量（device-delta）只在每卡单 GPU 进程时采信；任务可选写 `self_report.json`；无法归因标 unknown，不写 0。
- task 启动时按预测峰值加入 reservation；任务结束/失败/取消等统一释放；预约资源不被后续任务挤占。
- 外部 host/GPU 占用通过固定 host reserve 和每卡 `vram_reserve_mib` 留余量；已启动任务不驱逐、不为新外部任务让路。
- 选卡策略可配置：`least_loaded`（默认）、`best_fit`、`first_fit`、`round_robin`、`by_utilization`；只影响放得下的卡之间的选择，不改变准入余量判断。
- 监控分每任务（进程树）和整机（含外部占用），低开销。
- 每任务数据写 `<task_output>/resource_monitor/`；整机数据写实验根目录；监控不写 Optuna 库。
- host 内存硬保护：保留 `max(5 GiB, 5%)` 空闲；运行期看门狗，避免整机 OOM。
- 显存 OOM 只影响单个任务，记录并作为预测数据。

## 预测与准入

- 基于历史配置 / 资源样本估计需求分位数，冷启动收集样本。
- Optuna 冷启动：K=3 / 卡，纯随机，每卡同时 1 个任务，全部运行（host 保护除外）；网格模式可选冷启动，仍过滤 never_fits。
- 之后按预测峰值 reservation 准入；支持一卡多任务装箱。
- 失败作为删失下界供预测器学习；不把 estimate 回填成实测，不做 safety factor 棘轮。

## HPO

- 先 Optuna，接口可替换；单 study = 单流水线族。
- 调度器用 `ask/tell`；跳过/失败映射 `PRUNED`/`FAIL`；目标数支持 `completed+running` 与 `asked` 两种统计策略。
- 续跑加载已有 study 并追加；同一 study root 只允许一个 active dispatcher，启动时检测；旧 RUNNING 自动标 FAIL。
- 网格模式：有限组合完整尝试 n 遍；固定参数、不经过 TPE；结果仍写 study；默认 ramp（先每卡 1 个再一卡多任务），可选 K 轮冷启动；不可行组合记跳过不强行尝试；续跑按 study user attrs 覆盖。
- 暂不把失败反馈给生成器；加 `max_asked` 防死循环。

## 运行与可视化

- 核心：dispatcher + monitor + runner，单命令启动。
- 可视化可选、独立进程：资源面板 + Optuna Dashboard；可关闭/重启看历史；研发局域网访问，无鉴权。
- 一键启动器可选，拉起三个服务；核心不依赖面板。

## 非目标（当前）

- 多机、多卡任务、环节级拆分、任务内资源硬限制（cgroup / Job Object）、复杂反代 / 鉴权。
