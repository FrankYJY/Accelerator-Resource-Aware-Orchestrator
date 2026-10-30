#!/usr/bin/env bash
# 最小流水线模板：复制后替换 TODO 部分。
# 约定：
#   --config         适配器写好的 config.{json|yaml}
#   --experiment-dir 这个任务的实验文件夹；所有业务产物写这里
#   --result         结果文件（ORCH_RESULT_PATH）
#
# 设备可见性由 Runner 设置一次（CUDA_VISIBLE_DEVICES / ASCEND_RT_VISIBLE_DEVICES），
# 不要在这里覆盖。
#
# 注意：如果本脚本被复制到 .orchestrator/ 再运行，$0 会指向副本；
# 用 dirname "$0" 找同级资源时要小心。

set -euo pipefail

CONFIG=""
EXPERIMENT_DIR=""
RESULT=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --config) CONFIG="$2"; shift 2 ;;
    --experiment-dir) EXPERIMENT_DIR="$2"; shift 2 ;;
    --result) RESULT="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

: "${CONFIG:?missing --config}"
: "${EXPERIMENT_DIR:?missing --experiment-dir}"
: "${RESULT:?missing --result}"

mkdir -p "$EXPERIMENT_DIR"
mkdir -p "$(dirname "$RESULT")"

# TODO: 在这里读取 CONFIG、运行你的流水线，把业务产物写进 EXPERIMENT_DIR。
# 下面只是示例。
echo "task=${ORCH_TASK_ID:-unknown} device=${ORCH_DEVICE_ID:-unknown}" \
  > "$EXPERIMENT_DIR/run_info.txt"
echo "config: $CONFIG" >> "$EXPERIMENT_DIR/run_info.txt"

# TODO: 换成你的真实 objective（单值或列表）。
cat > "$RESULT" <<'JSON'
{"status": "ok", "objectives": [0.0], "error_type": null, "error_message": null}
JSON
