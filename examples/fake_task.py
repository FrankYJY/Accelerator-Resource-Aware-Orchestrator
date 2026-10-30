from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fake pipeline task for orchestrator smoke tests")
    parser.add_argument("--config", required=True)
    parser.add_argument("--result", default=os.environ.get("ORCH_RESULT_PATH"))
    parser.add_argument("--experiment-dir", default=os.environ.get("ORCH_EXPERIMENT_DIR"))
    args = parser.parse_args(argv)

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    mem_mb = float(config.get("mem_mb", 0) or 0)
    sleep_s = float(config.get("sleep_s", 1.0) or 0)
    score = float(config.get("score", 0.0) or 0.0)
    fail = bool(config.get("fail", False))

    print(f"[fake_task] task={os.environ.get('ORCH_TASK_ID')} mem_mb={mem_mb} sleep_s={sleep_s}")

    # Allocate and touch host memory so the monitor sees a realistic RSS peak.
    size = int(mem_mb * 1024 * 1024)
    buf = bytearray(size)
    for offset in range(0, size, 4096):
        buf[offset] = 1

    time.sleep(max(0.0, sleep_s))

    # Demo: business output goes to the task experiment dir, not the launch cwd.
    experiment_dir = Path(
        args.experiment_dir
        or os.environ.get("ORCH_EXPERIMENT_DIR")
        or os.environ.get("ORCH_WORKDIR", ".")
    )
    experiment_dir.mkdir(parents=True, exist_ok=True)
    (experiment_dir / "fake_output.txt").write_text(
        f"task={os.environ.get('ORCH_TASK_ID')} score={score}\n",
        encoding="utf-8",
    )

    payload = {"status": "ok", "objectives": [score]}
    code = 0
    if fail:
        payload = {
            "status": "failed",
            "error_type": "fake_failure",
            "error_message": "intentional failure from fake_task",
        }
        code = 1

    result_path = Path(args.result or (Path(os.environ.get("ORCH_WORKDIR", ".")) / "result.json"))
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps(payload), encoding="utf-8")
    print(f"[fake_task] wrote {result_path}")
    return code


if __name__ == "__main__":
    sys.exit(main())
