"""Small cross-platform process helpers used by the runner and stop CLI.

Linux is the primary target: /proc is used for process groups and the exact
start time (field 22 of ``/proc/<pid>/stat``).  Windows has no process groups
or /proc; psutil is used there and group operations degrade to individual
process termination.  macOS and other POSIX systems also fall back to psutil.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

try:  # psutil is a required runtime dependency, but keep imports forgiving.
    import psutil
except ImportError:  # pragma: no cover - only on broken installations
    psutil = None


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: int
    pgid: int | None
    # Linux /proc starttime (clock ticks since boot). None on Windows/macOS.
    starttime: int | None
    # Wall-clock creation time (seconds since epoch), when available.
    create_time: float | None
    cmdline: tuple[str, ...] = ()
    state: str = ""

    @property
    def alive(self) -> bool:
        return self.state != "Z"


def _read_proc_stat(pid: int) -> tuple[int, int, int, str] | None:
    """Return (ppid, pgid, starttime, state) from /proc/<pid>/stat."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # comm may contain spaces and parentheses; split after the last ')'.
    close = text.rfind(")")
    if close < 0:
        return None
    fields = text[close + 2 :].split()
    if len(fields) < 20:
        return None
    try:
        return int(fields[1]), int(fields[2]), int(fields[19]), fields[0]
    except (ValueError, IndexError):
        return None


def _read_proc_cmdline(pid: int) -> tuple[str, ...]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ()
    return tuple(
        part.decode("utf-8", errors="replace") for part in raw.split(b"\0") if part
    )


def _psutil_process_info(pid: int) -> ProcessInfo | None:
    if psutil is None:
        return None
    try:
        proc = psutil.Process(pid)
        with proc.oneshot():
            ppid = int(proc.ppid())
            create_time = float(proc.create_time())
            cmdline = tuple(str(part) for part in (proc.cmdline() or []))
            state = str(proc.status())
            if psutil is not None and state == getattr(psutil, "STATUS_ZOMBIE", "zombie"):
                state = "Z"
            try:
                pgid = os.getpgid(pid) if hasattr(os, "getpgid") else None
            except OSError:
                pgid = None
        return ProcessInfo(
            pid=pid,
            ppid=ppid,
            pgid=pgid,
            starttime=None,
            create_time=create_time,
            cmdline=cmdline,
            state=state,
        )
    except Exception:
        return None


def process_info(pid: int) -> ProcessInfo | None:
    if pid <= 0:
        return None
    if os.name == "posix" and Path("/proc").is_dir():
        stat = _read_proc_stat(pid)
        if stat is None:
            return None
        ppid, pgid, starttime, state = stat
        create_time = None
        if psutil is not None:
            try:
                create_time = float(psutil.Process(pid).create_time())
            except Exception:
                create_time = None
        return ProcessInfo(
            pid=pid,
            ppid=ppid,
            pgid=pgid,
            starttime=starttime,
            create_time=create_time,
            cmdline=_read_proc_cmdline(pid),
            state=state,
        )
    return _psutil_process_info(pid)


def process_starttime(pid: int) -> int | None:
    if os.name == "posix" and Path("/proc").is_dir():
        stat = _read_proc_stat(pid)
        return stat[2] if stat is not None else None
    return None


def process_create_time(pid: int) -> float | None:
    info = process_info(pid)
    return info.create_time if info is not None else None


def process_group(pid: int) -> int | None:
    if os.name == "posix" and hasattr(os, "getpgid"):
        try:
            return int(os.getpgid(pid))
        except OSError:
            return None
    return None


def snapshot_processes() -> dict[int, ProcessInfo]:
    """Return a pid -> ProcessInfo snapshot of all visible processes."""
    table: dict[int, ProcessInfo] = {}
    if os.name == "posix" and Path("/proc").is_dir():
        try:
            names = os.listdir("/proc")
        except OSError:
            names = []
        for name in names:
            if not name.isdigit():
                continue
            pid = int(name)
            stat = _read_proc_stat(pid)
            if stat is None:
                continue
            ppid, pgid, starttime, state = stat
            table[pid] = ProcessInfo(
                pid=pid,
                ppid=ppid,
                pgid=pgid,
                starttime=starttime,
                create_time=None,
                cmdline=_read_proc_cmdline(pid),
                state=state,
            )
        if table:
            return table

    if psutil is not None:
        for proc in psutil.process_iter(
            ["pid", "ppid", "create_time", "cmdline", "status"]
        ):
            try:
                info = proc.info
                pid = int(info["pid"])
                try:
                    pgid = os.getpgid(pid) if hasattr(os, "getpgid") else None
                except OSError:
                    pgid = None
                table[pid] = ProcessInfo(
                    pid=pid,
                    ppid=int(info.get("ppid") or 0),
                    pgid=pgid,
                    starttime=None,
                    create_time=(
                        float(info["create_time"])
                        if info.get("create_time") is not None
                        else None
                    ),
                    cmdline=tuple(str(part) for part in (info.get("cmdline") or [])),
                    state=(
                        "Z"
                        if psutil is not None
                        and str(info.get("status") or "")
                        == getattr(psutil, "STATUS_ZOMBIE", "zombie")
                        else str(info.get("status") or "")
                    ),
                )
            except Exception:
                continue
    return table


def is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    info = process_info(pid)
    if info is not None:
        return info.alive
    if os.name == "posix":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
    return bool(psutil is not None and psutil.pid_exists(pid))


def self_and_ancestors() -> set[int]:
    """PIDs of this process and every ancestor, used as a kill exclusion set."""
    chain: set[int] = set()
    pid = os.getpid()
    while pid > 0 and pid not in chain:
        chain.add(pid)
        info = process_info(pid)
        if info is None:
            break
        pid = info.ppid
    chain.add(1)
    return chain


def descendants(
    root_pids: Iterable[int],
    processes: Mapping[int, ProcessInfo] | None = None,
    exclude: set[int] | None = None,
) -> set[int]:
    """Recursively collect descendants of root_pids from a snapshot."""
    table = processes if processes is not None else snapshot_processes()
    excluded = exclude or set()
    children: dict[int, list[int]] = {}
    for info in table.values():
        if info.pid in excluded:
            continue
        children.setdefault(info.ppid, []).append(info.pid)
    found: set[int] = set()
    frontier = [pid for pid in root_pids if pid > 0]
    while frontier:
        next_frontier: list[int] = []
        for pid in frontier:
            for child in children.get(pid, []):
                if child in found or child in excluded:
                    continue
                found.add(child)
                next_frontier.append(child)
        frontier = next_frontier
    return found


def group_members(
    pgid: int,
    processes: Mapping[int, ProcessInfo] | None = None,
    exclude: set[int] | None = None,
) -> set[int]:
    if os.name != "posix" or pgid <= 1:
        return set()
    table = processes if processes is not None else snapshot_processes()
    excluded = exclude or set()
    return {
        info.pid
        for info in table.values()
        if info.pgid == pgid and info.pid not in excluded and info.alive
    }


def signal_pid(pid: int, sig: int) -> bool:
    if pid <= 1:
        return False
    try:
        if os.name == "nt":
            if psutil is None:
                return False
            proc = psutil.Process(pid)
            sigkill = getattr(signal, "SIGKILL", None)
            if sigkill is not None and sig == sigkill:
                proc.kill()
            else:
                proc.terminate()
            return True
        os.kill(pid, sig)
        return True
    except (OSError, ProcessLookupError, PermissionError):
        return False
    except Exception:
        return False


def signal_group(pgid: int | None, sig: int) -> bool:
    if os.name != "posix" or pgid is None or pgid <= 1:
        return False
    try:
        if pgid == os.getpgid(os.getpid()):
            return False
        os.killpg(pgid, sig)
        return True
    except (OSError, ProcessLookupError, PermissionError):
        return False
    except Exception:
        return False


def wait_gone(
    pids: Iterable[int], timeout_s: float, interval_s: float = 0.1
) -> set[int]:
    remaining = {pid for pid in pids if is_alive(pid)}
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while remaining and time.monotonic() < deadline:
        time.sleep(interval_s)
        remaining = {pid for pid in remaining if is_alive(pid)}
    return remaining


def new_session_kwargs() -> dict[str, object]:
    """Popen kwargs that put a child in its own process group/session."""
    if os.name == "nt":
        return {
            "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        }
    return {"start_new_session": True}


def is_python_cmdline(cmdline: Iterable[str]) -> bool:
    parts = [str(part) for part in cmdline if part]
    if not parts:
        return False
    name = Path(parts[0]).name.lower()
    return name.startswith("python") or name.startswith("pypy")


def has_module(cmdline: Iterable[str], module: str) -> bool:
    parts = [str(part) for part in cmdline if part]
    for index, part in enumerate(parts[:-1]):
        if part == "-m" and parts[index + 1] == module:
            return True
    return False


def _norm_for_match(value: str) -> str:
    text = value.replace("\\", "/")
    return text.lower() if os.name == "nt" else text


def cmdline_scope_match(
    cmdline: Iterable[str],
    root: Path,
    config_path: Path | None = None,
) -> bool:
    """True when an argv contains this experiment root/config path.

    The active-run marker is authoritative; this is only used by the fallback
    scan.  Empty values never match (an empty pattern would match everything).
    """
    root_text = _norm_for_match(str(root))
    config_raw = str(config_path) if config_path is not None else ""
    if config_raw in {"", "."}:
        config_raw = ""
    config_text = _norm_for_match(config_raw)
    root_name = _norm_for_match(root.name)
    for part in cmdline:
        if not part:
            continue
        text = _norm_for_match(str(part))
        if config_text and config_text in text:
            return True
        if root_text and root_text in text:
            return True
        if len(root_name) >= 3 and root_name in text:
            return True
    return False
