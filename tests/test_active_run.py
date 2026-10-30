from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path

import psutil
import pytest

from orchestrator.active_run import ActiveRunError, ActiveRunLease


def _marker_path(root: Path) -> Path:
    return root / "orchestrator" / "active_run.json"


def _write_marker(root: Path, *, pid: int, create_time: float | None, age_s: float) -> None:
    path = _marker_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    path.write_text(
        json.dumps(
            {
                "hostname": socket.gethostname(),
                "pid": pid,
                "pid_create_time": create_time,
                "started_at": now - age_s,
                "heartbeat_at": now - age_s,
                "version": 1,
            }
        ),
        encoding="utf-8",
    )


def test_second_acquire_is_rejected(tmp_path: Path) -> None:
    first = ActiveRunLease(tmp_path, stale_timeout_s=60)
    first.acquire()
    try:
        second = ActiveRunLease(tmp_path, stale_timeout_s=60)
        with pytest.raises(ActiveRunError, match="another dispatcher"):
            second.acquire()
    finally:
        first.release()


def test_dead_pid_marker_is_taken_over(tmp_path: Path) -> None:
    _write_marker(tmp_path, pid=999999, create_time=1.0, age_s=120)
    lease = ActiveRunLease(tmp_path, stale_timeout_s=30)
    lease.acquire()
    assert _marker_path(tmp_path).exists()
    lease.release()
    assert not _marker_path(tmp_path).exists()


def test_live_pid_with_stale_heartbeat_needs_force(tmp_path: Path) -> None:
    proc = psutil.Process(os.getpid())
    _write_marker(tmp_path, pid=os.getpid(), create_time=proc.create_time(), age_s=120)
    lease = ActiveRunLease(tmp_path, stale_timeout_s=30)
    with pytest.raises(ActiveRunError, match="--force"):
        lease.acquire()

    forced = ActiveRunLease(tmp_path, force=True, stale_timeout_s=30)
    forced.acquire()
    assert _marker_path(tmp_path).exists()
    forced.release()
