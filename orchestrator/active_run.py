from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .processes import process_group, process_info
from .utils import atomic_write_json, ensure_dir, read_json

logger = logging.getLogger(__name__)


class ActiveRunError(RuntimeError):
    """Another dispatcher appears to be active on this study root."""


@dataclass
class ActiveRunInfo:
    hostname: str
    pid: int
    pid_create_time: float | None
    started_at: float
    heartbeat_at: float
    version: int = 1
    # Linux-only group id and /proc starttime (field 22). Both are optional for
    # compatibility with markers written by older versions.
    pgid: int | None = None
    pid_starttime: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "hostname": self.hostname,
            "pid": self.pid,
            "pid_create_time": self.pid_create_time,
            "pgid": self.pgid,
            "pid_starttime": self.pid_starttime,
            "started_at": self.started_at,
            "heartbeat_at": self.heartbeat_at,
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ActiveRunInfo":
        return cls(
            hostname=str(data["hostname"]),
            pid=int(data["pid"]),
            pid_create_time=(
                float(data["pid_create_time"])
                if data.get("pid_create_time") is not None
                else None
            ),
            started_at=float(data.get("started_at", 0.0)),
            heartbeat_at=float(data.get("heartbeat_at", 0.0)),
            version=int(data.get("version", 1)),
            pgid=int(data["pgid"]) if data.get("pgid") is not None else None,
            pid_starttime=(
                int(data["pid_starttime"])
                if data.get("pid_starttime") is not None
                else None
            ),
        )


def _process_info(pid: int) -> tuple[bool, float | None, int | None]:
    info = process_info(pid)
    if info is None or not info.alive:
        return False, None, None
    return True, info.create_time, info.starttime


class ActiveRunLease:
    """Soft lease used to detect (not hard-lock) another active dispatcher.

    The marker lives at <experiment_root>/orchestrator/active_run.json.
    It is updated by a heartbeat thread and removed on graceful shutdown.
    """

    def __init__(
        self,
        experiment_root: str | Path,
        *,
        force: bool = False,
        heartbeat_interval_s: float = 5.0,
        stale_timeout_s: float = 30.0,
    ) -> None:
        self.experiment_root = Path(experiment_root)
        self.path = self.experiment_root / "orchestrator" / "active_run.json"
        self.force = bool(force)
        self.heartbeat_interval_s = max(1.0, float(heartbeat_interval_s))
        self.stale_timeout_s = max(self.heartbeat_interval_s * 2, float(stale_timeout_s))
        self.hostname = socket.gethostname()
        self.pid = os.getpid()
        _, self.pid_create_time, self.pid_starttime = _process_info(self.pid)
        self.pgid = process_group(self.pid)
        self.info: ActiveRunInfo | None = None

    # ------------------------------------------------------------------
    def acquire(self) -> None:
        ensure_dir(self.path.parent)
        existing = self._read_existing()
        if existing is not None:
            state = self._classify(existing)
            if state == "active":
                raise ActiveRunError(self._active_message(existing))
            if state == "stale_alive" and not self.force:
                raise ActiveRunError(
                    self._active_message(existing)
                    + " heartbeat is stale but that PID is still alive; "
                    "use --force to take over after checking it."
                )
            if state == "stale_alive":
                logger.warning("Taking over stale lease with live pid %s due to --force", existing.pid)
            else:
                logger.warning("Taking over stale active-run marker from pid %s", existing.pid)
            self._write_marker(replace=True)
            return

        self._write_marker(replace=False)
        # Another process may have won the O_EXCL race; re-check it.
        existing = self._read_existing()
        if existing is not None and existing.pid != self.pid:
            state = self._classify(existing)
            if state == "active":
                raise ActiveRunError(self._active_message(existing))
            if state == "stale_alive" and not self.force:
                raise ActiveRunError(
                    self._active_message(existing)
                    + " heartbeat is stale but that PID is still alive; "
                    "use --force to take over after checking it."
                )
            logger.warning("Taking over stale active-run marker from pid %s", existing.pid)
            self._write_marker(replace=True)

    def heartbeat(self) -> bool:
        existing = self._read_existing()
        if existing is None:
            logger.warning("Active-run marker disappeared; not recreating it automatically")
            return False
        if existing.pid != self.pid or existing.hostname != self.hostname:
            logger.warning("Active-run marker is no longer owned by this process")
            return False
        existing.heartbeat_at = time.time()
        atomic_write_json(self.path, existing.to_dict())
        self.info = existing
        return True

    def release(self) -> None:
        try:
            existing = self._read_existing()
        except ActiveRunError:
            logger.warning("Active-run marker became unreadable during release: %s", self.path)
            return
        if existing is None:
            return
        if existing.pid == self.pid and existing.hostname == self.hostname:
            try:
                self.path.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------
    def _read_existing(self) -> ActiveRunInfo | None:
        data = read_json(self.path, None)
        if data is None:
            if self.path.exists():
                raise ActiveRunError(
                    f"active-run marker is unreadable: {self.path}; inspect/remove it manually"
                )
            return None
        if not isinstance(data, dict):
            raise ActiveRunError(f"active-run marker is not an object: {self.path}")
        try:
            return ActiveRunInfo.from_dict(data)
        except (KeyError, TypeError, ValueError) as exc:
            raise ActiveRunError(
                f"active-run marker is unreadable: {self.path}; inspect/remove it manually"
            ) from exc

    def _classify(self, info: ActiveRunInfo) -> str:
        now = time.time()
        fresh = (now - info.heartbeat_at) <= self.stale_timeout_s
        if info.hostname != self.hostname:
            return "active" if fresh else "stale"
        alive, create_time, starttime = _process_info(info.pid)
        same_by_start = (
            info.pid_starttime is not None
            and starttime is not None
            and info.pid_starttime == starttime
        )
        same_by_create = (
            create_time is not None
            and info.pid_create_time is not None
            and abs(create_time - info.pid_create_time) < 1.0
        )
        same_process = alive and (same_by_start or same_by_create)
        if same_process and fresh:
            return "active"
        if same_process:
            return "stale_alive"
        return "stale"

    def _write_marker(self, *, replace: bool) -> None:
        now = time.time()
        info = ActiveRunInfo(
            hostname=self.hostname,
            pid=self.pid,
            pid_create_time=self.pid_create_time,
            started_at=now,
            heartbeat_at=now,
            pgid=self.pgid,
            pid_starttime=self.pid_starttime,
        )
        if replace:
            atomic_write_json(self.path, info.to_dict())
            self.info = info
            return
        payload = json.dumps(info.to_dict(), ensure_ascii=False).encode("utf-8")
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            self.info = info
            return
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        self.info = info

    def _active_message(self, info: ActiveRunInfo) -> str:
        age = max(0.0, time.time() - info.heartbeat_at)
        return (
            f"another dispatcher appears to be running on this study root: "
            f"{self.experiment_root} (host={info.hostname}, pid={info.pid}, "
            f"heartbeat_age={age:.1f}s, marker={self.path})"
        )


class HeartbeatThread(threading.Thread):
    def __init__(self, lease: ActiveRunLease) -> None:
        super().__init__(name="active-run-heartbeat", daemon=True)
        self.lease = lease
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        while not self._stop.wait(self.lease.heartbeat_interval_s):
            try:
                if not self.lease.heartbeat():
                    return
            except Exception:
                logger.exception("active-run heartbeat failed")
