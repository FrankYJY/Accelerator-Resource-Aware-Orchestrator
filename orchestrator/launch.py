from __future__ import annotations

import argparse
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from .config import OrchestratorConfig, load_config
from .utils import ensure_dir

logger = logging.getLogger(__name__)
_REPO_ROOT = Path(__file__).resolve().parents[1]


def _spawn(command: list[str], log_path: Path) -> tuple[subprocess.Popen, object]:
    ensure_dir(log_path.parent)
    fh = open(log_path, "a", encoding="utf-8")
    logger.info("Starting: %s", " ".join(command))
    proc = subprocess.Popen(command, cwd=str(_REPO_ROOT), stdout=fh, stderr=subprocess.STDOUT, text=True)
    return proc, fh


def _terminate(proc: subprocess.Popen | None, grace_s: float = 5.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=grace_s)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _request_core_stop(config: OrchestratorConfig, core: subprocess.Popen | None, timeout_s: float = 20.0) -> None:
    """Ask the core to shut down gracefully via a stop file, then escalate."""
    if core is None or core.poll() is not None:
        return
    stop_file = config.orchestrator_root / "stop"
    ensure_dir(stop_file.parent)
    stop_file.write_text("stop\n", encoding="utf-8")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if core.poll() is not None:
            return
        time.sleep(0.25)
    logger.warning("Core did not stop within %.0fs; terminating", timeout_s)


def _wait_core_ready(config: OrchestratorConfig, proc: subprocess.Popen, timeout_s: float = 60.0) -> bool:
    state_path = config.orchestrator_root / "state.json"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        if state_path.exists():
            return True
        time.sleep(0.25)
    return False


def _hpo_command(config: OrchestratorConfig) -> list[str] | None:
    exe = shutil.which("optuna-dashboard")
    if exe:
        return [
            exe,
            config.study.storage,
            "--host",
            config.dashboard.hpo_host,
            "--port",
            str(config.dashboard.hpo_port),
        ]
    # Some installations only expose the module.
    try:
        import optuna_dashboard  # noqa: F401

        return [
            sys.executable,
            "-m",
            "optuna_dashboard",
            config.study.storage,
            "--host",
            config.dashboard.hpo_host,
            "--port",
            str(config.dashboard.hpo_port),
        ]
    except ImportError:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch core + optional dashboards")
    parser.add_argument("--config", required=True)
    parser.add_argument("--no-panels", action="store_true", help="start only the core")
    parser.add_argument("--only-panels", action="store_true", help="start only dashboards")
    parser.add_argument(
        "--force",
        action="store_true",
        help="pass --force to the core to take over a stale live-PID active-run marker",
    )
    args = parser.parse_args(argv)

    config = load_config(args.config)
    config.prepare_dirs()
    ensure_dir(config.logs_root)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    core: subprocess.Popen | None = None
    panels: list[subprocess.Popen] = []
    handles: list[object] = []

    try:
        if not args.only_panels:
            core_cmd = [sys.executable, "-m", "orchestrator.run", "--config", str(Path(args.config).resolve())]
            if args.force:
                core_cmd.append("--force")
            core, h = _spawn(core_cmd, config.logs_root / "core.log")
            handles.append(h)
            if not _wait_core_ready(config, core):
                logger.error("Core did not become ready; see %s", config.logs_root / "core.log")
                _terminate(core)
                return 1

        want_panels = config.dashboard.enabled and not args.no_panels
        if want_panels:
            resource_cmd = [
                sys.executable,
                "-m",
                "orchestrator.dashboard.resource",
                "--root",
                str(config.experiment_root),
                "--host",
                config.dashboard.resource_host,
                "--port",
                str(config.dashboard.resource_port),
                "--interval-ms",
                str(int(config.dashboard.interval_s * 1000)),
            ]
            proc, h = _spawn(resource_cmd, config.logs_root / "resource_panel.log")
            panels.append(proc)
            handles.append(h)

            hpo_cmd = _hpo_command(config)
            if hpo_cmd is None:
                logger.warning("optuna-dashboard is not installed; HPO panel skipped")
            else:
                proc, h = _spawn(hpo_cmd, config.logs_root / "hpo_panel.log")
                panels.append(proc)
                handles.append(h)

        if core is None:
            # --only-panels: stay alive until interrupted.
            while True:
                time.sleep(0.5)
                if panels and all(p.poll() is not None for p in panels):
                    return 0
        else:
            while True:
                code = core.poll()
                if code is not None:
                    logger.info("Core exited with code %s; stopping panels", code)
                    return code
                time.sleep(0.25)
    except KeyboardInterrupt:
        logger.info("Interrupted; stopping panels then core")
        return 0
    finally:
        for proc in panels:
            _terminate(proc)
        if core is not None and core.poll() is None:
            _request_core_stop(config, core)
            _terminate(core)
        for h in handles:
            try:
                h.close()  # type: ignore[attr-defined]
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
