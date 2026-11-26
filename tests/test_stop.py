from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import psutil
import pytest

from orchestrator.processes import (
    ProcessInfo,
    cmdline_scope_match,
    new_session_kwargs,
    process_info,
)
from orchestrator.stop import _scan_core_targets

REPO = Path(__file__).resolve().parents[1]
POSIX = os.name == "posix"


def _run(*args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "orchestrator.stop", *args],
        cwd=REPO,
        text=True,
        capture_output=True,
        timeout=timeout,
    )


def _identity(pid: int) -> dict:
    info = process_info(pid)
    assert info is not None
    return {
        "pgid": info.pgid,
        "pid_starttime": info.starttime,
        "pid_create_time": info.create_time,
    }


_FAKE_RUN = r'''
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None


def _starttime(pid: int):
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return int(text[text.rfind(")") + 2:].split()[19])
    except Exception:
        return None


def _identity(pid: int):
    create_time = None
    if psutil is not None:
        try:
            create_time = psutil.Process(pid).create_time()
        except Exception:
            pass
    return {
        "pid": pid,
        "pgid": os.getpgid(pid) if hasattr(os, "getpgid") else None,
        "pid_starttime": _starttime(pid),
        "pid_create_time": create_time,
    }


def _child_kwargs():
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--config", default=None)
    args = parser.parse_args()
    root = Path(args.root)
    orch = root / "orchestrator"
    orch.mkdir(parents=True, exist_ok=True)
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        **(_child_kwargs()),
    )
    marker = {
        "hostname": socket.gethostname(),
        "pid": os.getpid(),
        "started_at": time.time(),
        "heartbeat_at": time.time(),
        "version": 1,
        **_identity(os.getpid()),
    }
    (orch / "active_run.json").write_text(json.dumps(marker), encoding="utf-8")
    state = {
        "running": [
            {
                "task_id": "fake-000000",
                "trial_id": "0",
                "family": "fake",
                "pid": child.pid,
                "started_at": time.time(),
                "command": [sys.executable, "-c", "import time; time.sleep(120)"],
                **_identity(child.pid),
            }
        ]
    }
    (orch / "state.json").write_text(json.dumps(state), encoding="utf-8")

    stopping = False

    def _term(signum, frame):
        nonlocal stopping
        stopping = True

    if os.name == "posix":
        signal.signal(signal.SIGTERM, _term)

    stop_file = orch / "stop"
    while not stopping and not stop_file.exists():
        time.sleep(0.05)

    try:
        child.terminate()
        child.wait(timeout=3)
    except Exception:
        try:
            child.kill()
        except Exception:
            pass
    try:
        (orch / "active_run.json").unlink()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


@dataclass
class FakeCore:
    proc: subprocess.Popen
    root: Path
    child_pid: int

    def cleanup(self) -> None:
        for pid in (self.child_pid, self.proc.pid):
            if pid and psutil.pid_exists(pid):
                try:
                    psutil.Process(pid).kill()
                except Exception:
                    pass
        if self.proc.poll() is None:
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass


def _start_fake_core(tmp_path: Path, name: str) -> FakeCore:
    base = tmp_path / name
    pkg = base / "pkg"
    (pkg / "orchestrator").mkdir(parents=True, exist_ok=True)
    (pkg / "orchestrator" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "orchestrator" / "run.py").write_text(_FAKE_RUN, encoding="utf-8")
    root = base / "runs"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(pkg)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "orchestrator.run",
            "--root",
            str(root),
            "--config",
            str(base / "fake.yaml"),
        ],
        cwd=str(base),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **new_session_kwargs(),
    )
    deadline = time.time() + 10
    while time.time() < deadline:
        marker = root / "orchestrator" / "active_run.json"
        state = root / "orchestrator" / "state.json"
        if marker.exists() and state.exists():
            data = json.loads(state.read_text(encoding="utf-8"))
            if data.get("running"):
                return FakeCore(proc, root, int(data["running"][0]["pid"]))
        if proc.poll() is not None:
            raise AssertionError("fake core exited before becoming ready")
        time.sleep(0.05)
    proc.kill()
    raise AssertionError("fake core did not write marker/state in time")


def _wait_gone(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not psutil.pid_exists(pid):
            return True
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except Exception:
            return True
        time.sleep(0.05)
    return False


def test_scan_excludes_bash_wrapper_and_self(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    table = {
        100: ProcessInfo(
            100,
            1,
            100,
            111,
            None,
            ("python", "-m", "orchestrator.run", "--root", str(root)),
        ),
        101: ProcessInfo(
            101,
            1,
            101,
            222,
            None,
            ("bash", "-c", "python -m orchestrator.run --root " + str(root)),
        ),
        102: ProcessInfo(
            102,
            1,
            102,
            333,
            None,
            ("python", "-m", "orchestrator.stop", "--root", str(root)),
        ),
    }
    cores, launchers = _scan_core_targets(table, root, None, {102})
    assert [target.pid for target in cores] == [100]
    assert launchers == []


def test_stop_fake_core_and_child(tmp_path: Path) -> None:
    fake = _start_fake_core(tmp_path, "one")
    try:
        result = _run(
            "--root", str(fake.root), "--yes", "--via-file", "--wait", "5"
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert _wait_gone(fake.proc.pid)
        assert _wait_gone(fake.child_pid)
        assert not (fake.root / "orchestrator" / "active_run.json").exists()
    finally:
        fake.cleanup()


@pytest.mark.skipif(not POSIX, reason="SIGTERM graceful path is POSIX-only")
def test_stop_sigterm_graceful(tmp_path: Path) -> None:
    fake = _start_fake_core(tmp_path, "sigterm")
    try:
        result = _run("--root", str(fake.root), "--yes", "--wait", "5")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _wait_gone(fake.proc.pid)
        assert _wait_gone(fake.child_pid)
    finally:
        fake.cleanup()


def test_stop_dry_run_does_not_kill(tmp_path: Path) -> None:
    fake = _start_fake_core(tmp_path, "dry")
    try:
        result = _run("--root", str(fake.root), "--dry-run")
        assert result.returncode == 0
        assert "core" in result.stdout
        assert fake.proc.poll() is None
        assert psutil.pid_exists(fake.child_pid)
    finally:
        fake.cleanup()


def test_stop_with_config_anchor(tmp_path: Path) -> None:
    fake = _start_fake_core(tmp_path, "config-anchor")
    config = tmp_path / "config-anchor" / "config.yaml"
    config.write_text(
        f"experiment_root: {str(fake.root)!r}\n"
        "source:\n"
        "  module: examples.fake_search\n",
        encoding="utf-8",
    )
    try:
        result = _run(
            "--config", str(config), "--yes", "--via-file", "--wait", "5"
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert _wait_gone(fake.proc.pid)
        assert _wait_gone(fake.child_pid)
    finally:
        fake.cleanup()


def test_stop_idempotent(tmp_path: Path) -> None:
    fake = _start_fake_core(tmp_path, "idem")
    try:
        first = _run("--root", str(fake.root), "--yes", "--via-file", "--wait", "5")
        assert first.returncode == 0
        second = _run("--root", str(fake.root), "--yes", "--wait", "2")
        assert second.returncode == 0
        assert "Already stopped" in second.stdout
    finally:
        fake.cleanup()


def test_stop_isolation(tmp_path: Path) -> None:
    one = _start_fake_core(tmp_path, "iso-one")
    two = _start_fake_core(tmp_path, "iso-two")
    try:
        result = _run("--root", str(one.root), "--yes", "--via-file", "--wait", "5")
        assert result.returncode == 0
        assert _wait_gone(one.proc.pid)
        assert two.proc.poll() is None
        assert psutil.pid_exists(two.child_pid)
    finally:
        one.cleanup()
        two.cleanup()


def test_stop_orphan_child_after_core_killed(tmp_path: Path) -> None:
    fake = _start_fake_core(tmp_path, "orphan")
    try:
        psutil.Process(fake.proc.pid).kill()
        fake.proc.wait(timeout=5)
        assert psutil.pid_exists(fake.child_pid)
        result = _run("--root", str(fake.root), "--yes", "--wait", "2")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _wait_gone(fake.child_pid)
        assert "--force" in result.stderr
    finally:
        fake.cleanup()


def test_stop_pid_reuse_refused(tmp_path: Path) -> None:
    root = tmp_path / "reused" / "runs"
    (root / "orchestrator").mkdir(parents=True)
    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        **new_session_kwargs(),
    )
    try:
        info = process_info(sleeper.pid)
        assert info is not None
        marker = {
            "hostname": __import__("socket").gethostname(),
            "pid": sleeper.pid,
            "pid_starttime": info.starttime,
            "pid_create_time": (
                (info.create_time or 0.0) - 100.0
                if info.starttime is None
                else None
            ),
            "started_at": time.time(),
            "heartbeat_at": time.time(),
            "version": 1,
        }
        if info.starttime is not None:
            marker["pid_starttime"] = info.starttime + 1
        (root / "orchestrator" / "active_run.json").write_text(
            json.dumps(marker), encoding="utf-8"
        )
        result = _run("--root", str(root), "--yes", "--wait", "2")
        assert result.returncode == 2
        assert "refusing" in result.stderr.lower()
        assert sleeper.poll() is None
    finally:
        if sleeper.poll() is None:
            sleeper.kill()


def test_stop_keep_panels(tmp_path: Path) -> None:
    fake = _start_fake_core(tmp_path, "keep")
    panel = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        **new_session_kwargs(),
    )
    try:
        panel_info = process_info(panel.pid)
        assert panel_info is not None
        marker = {
            "hostname": __import__("socket").gethostname(),
            "root": str(fake.root.resolve()),
            "config": None,
            "launcher": {"pid": None},
            "panels": [
                {
                    "kind": "resource",
                    "pid": panel.pid,
                    "pgid": panel_info.pgid,
                    "pid_starttime": panel_info.starttime,
                    "pid_create_time": panel_info.create_time,
                }
            ],
        }
        (fake.root / "orchestrator" / "panels.json").write_text(
            json.dumps(marker), encoding="utf-8"
        )
        result = _run(
            "--root",
            str(fake.root),
            "--yes",
            "--keep-panels",
            "--via-file",
            "--wait",
            "5",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert _wait_gone(fake.proc.pid)
        assert panel.poll() is None
        assert (fake.root / "orchestrator" / "panels.json").exists()

        second = _run("--root", str(fake.root), "--yes", "--wait", "2")
        assert second.returncode == 0
        assert _wait_gone(panel.pid)
    finally:
        fake.cleanup()
        if panel.poll() is None:
            panel.kill()


def test_stop_keep_panels_without_core_returns_fast(tmp_path: Path) -> None:
    root = tmp_path / "only-panels" / "runs"
    (root / "orchestrator").mkdir(parents=True)
    panel = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        **new_session_kwargs(),
    )
    try:
        panel_info = process_info(panel.pid)
        assert panel_info is not None
        (root / "orchestrator" / "panels.json").write_text(
            json.dumps(
                {
                    "hostname": __import__("socket").gethostname(),
                    "root": str(root.resolve()),
                    "launcher": {"pid": None},
                    "panels": [
                        {
                            "kind": "resource",
                            "pid": panel.pid,
                            "pgid": panel_info.pgid,
                            "pid_starttime": panel_info.starttime,
                            "pid_create_time": panel_info.create_time,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        result = _run(
            "--root", str(root), "--yes", "--keep-panels", "--wait", "1"
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Core is already stopped" in result.stdout
        assert panel.poll() is None
    finally:
        if panel.poll() is None:
            panel.kill()


def test_launch_control_hint_contains_commands(tmp_path: Path) -> None:
    from orchestrator.config import load_config
    from orchestrator.launch import _print_control_hint

    config = load_config(REPO / "examples" / "config.example.yaml")
    # The helper only reads paths/ports/study name; avoid writing anything.
    from io import StringIO
    from contextlib import redirect_stdout

    buffer = StringIO()
    with redirect_stdout(buffer):
        _print_control_hint(config, Path("cfg.yaml"), panels=[])
    text = buffer.getvalue()
    assert "python -m orchestrator.stop --config cfg.yaml" in text
    assert "python -m orchestrator.stop --root" in text
    assert "--dry-run" in text
    assert "python -m orchestrator.pause --config cfg.yaml" in text
    assert "python -m orchestrator.pause --config cfg.yaml --status" in text
    assert "python -m orchestrator.pause --config cfg.yaml --resume" in text
