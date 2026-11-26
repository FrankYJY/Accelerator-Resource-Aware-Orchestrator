"""Pause/resume generation for a running orchestrator.

Pause is a persistent file signal: ``<experiment_root>/orchestrator/pause``.
While present the dispatcher stops asking for new trials and does not start
queued tasks; already-running tasks continue to completion and are still
monitored. Removing the file resumes generation and scheduling.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import OrchestratorConfig, load_config
from .processes import is_alive
from .utils import ensure_dir, read_json

PAUSE_FILE = "pause"


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # exit 1 per the documented contract
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr)
        raise SystemExit(1)


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        description="Pause or resume generation for a running orchestrator",
        epilog=(
            "Pause stops new trials and queued task starts; running tasks "
            "continue. The pause file is not removed at startup."
        ),
    )
    parser.add_argument("--config", help="experiment JSON/YAML config")
    parser.add_argument("--root", help="experiment root (wins over --config)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--resume",
        action="store_true",
        help="remove the pause file and resume generation/scheduling",
    )
    group.add_argument(
        "--status",
        action="store_true",
        help="show pause/core state without changing anything",
    )
    return parser


def _resolve_root(args: argparse.Namespace) -> Path:
    if args.config and args.root:
        print(
            "WARNING: both --config and --root were given; --root wins",
            file=sys.stderr,
        )
    if args.root:
        root = Path(args.root).expanduser().resolve()
    elif args.config:
        config_path = Path(args.config).expanduser().resolve()
        if not config_path.is_file():
            raise ValueError(f"config file not found: {config_path}")
        config: OrchestratorConfig = load_config(config_path)
        root = config.experiment_root
    else:
        raise ValueError("either --config or --root is required")
    if not root.is_dir():
        raise ValueError(f"experiment root is not a directory: {root}")
    return root


def _marker_core(root: Path) -> tuple[int | None, bool]:
    data = read_json(root / "orchestrator" / "active_run.json", None)
    if not isinstance(data, dict):
        return None, False
    try:
        pid = int(data["pid"])
    except (KeyError, TypeError, ValueError):
        return None, False
    return pid, is_alive(pid)


def _status(root: Path, pause_path: Path) -> None:
    print(f"pause file: {pause_path} ({'present' if pause_path.exists() else 'missing'})")
    state = read_json(root / "orchestrator" / "state.json", None)
    if isinstance(state, dict):
        print(f"state: mode={state.get('mode')} paused={state.get('paused')}")
    else:
        print("state: missing or unreadable")
    pid, alive = _marker_core(root)
    if pid is None:
        print("core: no active-run marker")
    else:
        print(f"core: pid={pid} ({'alive' if alive else 'not running'})")


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        root = _resolve_root(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    pause_path = root / "orchestrator" / PAUSE_FILE
    if args.status:
        _status(root, pause_path)
        return 0

    if args.resume:
        if not pause_path.exists():
            print(f"Not paused: {pause_path} does not exist")
            return 0
        try:
            pause_path.unlink()
        except OSError as exc:
            print(f"ERROR: could not remove pause file: {exc}", file=sys.stderr)
            return 1
        print(f"Resumed: removed {pause_path}")
        return 0

    if pause_path.exists():
        print(f"Already paused: {pause_path}")
        return 0
    try:
        ensure_dir(pause_path.parent)
        pause_path.write_text(f"pause\n", encoding="utf-8")
    except OSError as exc:
        print(f"ERROR: could not write pause file: {exc}", file=sys.stderr)
        return 1
    pid, alive = _marker_core(root)
    if pid is None or not alive:
        print(
            "WARNING: no live core found; the pause file will apply to the "
            "next core started on this root",
            file=sys.stderr,
        )
    print(f"Paused: {pause_path}")
    print("New trials and queued task starts are stopped; running tasks continue.")
    print(
        f"Resume with: python -m orchestrator.pause --root {root} --resume"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
