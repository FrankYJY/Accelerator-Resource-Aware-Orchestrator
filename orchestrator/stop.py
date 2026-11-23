"""Stop a detached orchestrator without the original terminal.

The active-run marker is authoritative; a /proc scan is only a fallback.  Trial
ownership is taken from process groups recorded in state.json (Runner starts
each trial in a new session), not from project-specific command-line arguments.
PID start times are validated before every signal to avoid PID-reuse kills.
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

from .config import OrchestratorConfig, load_config
from .processes import (
    ProcessInfo,
    cmdline_scope_match,
    descendants,
    group_members,
    has_module,
    is_alive,
    is_python_cmdline,
    process_info,
    self_and_ancestors,
    signal_group,
    signal_pid,
    snapshot_processes,
)
from .utils import atomic_write_json, read_json

ACTIVE_RUN_FILE = "active_run.json"
PANELS_FILE = "panels.json"
STOP_FILE = "stop"
KEEP_PANELS_FILE = "keep_panels"
DESCENDANT_GRACE_S = 10.0
KEEP_MARKER_WAIT_S = 5.0
SIGTERM = signal.SIGTERM
SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)


# ---------------------------------------------------------------------------
# Targets and markers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    role: str
    pid: int | None = None
    pgid: int | None = None
    starttime: int | None = None
    create_time: float | None = None
    cmdline: tuple[str, ...] = ()
    source: str = ""
    task_id: str | None = None
    group_only: bool = False

    @property
    def label(self) -> str:
        if self.task_id:
            return f"{self.role}[{self.task_id}]"
        return self.role


@dataclass
class ActiveMarker:
    path: Path
    hostname: str
    pid: int
    pgid: int | None
    starttime: int | None
    create_time: float | None


@dataclass
class PanelMarker:
    hostname: str
    root: str
    entries: list[dict]
    launcher: dict | None = None


@dataclass
class Discovery:
    root: Path
    core: list[Target] = field(default_factory=list)
    trials: list[Target] = field(default_factory=list)
    groups: list[Target] = field(default_factory=list)
    panels: list[Target] = field(default_factory=list)
    launchers: list[Target] = field(default_factory=list)
    marker: ActiveMarker | None = None
    warnings: list[str] = field(default_factory=list)
    fatal: str | None = None
    unsafe_reason: str | None = None
    table: dict[int, ProcessInfo] = field(default_factory=dict)
    self_chain: set[int] = field(default_factory=set)


def _target_from_info(role: str, info: ProcessInfo, source: str) -> Target:
    return Target(
        role=role,
        pid=info.pid,
        pgid=info.pgid,
        starttime=info.starttime,
        create_time=info.create_time,
        cmdline=info.cmdline,
        source=source,
    )


def _same_target(target: Target, info: ProcessInfo | None) -> bool:
    if info is None or not info.alive:
        return False
    if target.starttime is not None:
        return info.starttime is not None and target.starttime == info.starttime
    if target.create_time is not None:
        return (
            info.create_time is not None
            and abs(target.create_time - info.create_time) < 1.0
        )
    return False


def _lookup_info(
    pid: int,
    table: Mapping[int, ProcessInfo],
    *,
    need_create_time: bool = False,
) -> ProcessInfo | None:
    """Prefer the snapshot; refresh if an old marker only has create_time.

    /proc snapshots intentionally leave create_time empty for speed. An older
    active-run marker may have pid_create_time but no pid_starttime, so a
    refresh through process_info() is needed to validate it.
    """
    info = table.get(pid)
    if info is None:
        return process_info(pid) if pid > 0 else None
    if need_create_time and info.create_time is None:
        refreshed = process_info(pid)
        if refreshed is not None:
            return refreshed
    return info


def _target_alive(target: Target, exchange: Mapping[int, ProcessInfo] | None = None) -> bool:
    if target.group_only:
        if target.pgid is None:
            return False
        table = exchange if exchange is not None else snapshot_processes()
        return bool(group_members(target.pgid, table))
    if target.pid is None:
        return False
    info = process_info(target.pid)
    if info is None or not info.alive:
        return False
    return _same_target(target, info)


def _safe_pgid(pgid: int | None, self_chain: set[int], forbidden: set[int]) -> bool:
    if os.name != "posix" or pgid is None or pgid <= 1:
        return False
    if pgid in self_chain or pgid in forbidden:
        return False
    try:
        if pgid == os.getpgid(os.getpid()):
            return False
    except OSError:
        pass
    return True


def _read_active_marker(root: Path) -> tuple[ActiveMarker | None, str | None]:
    path = root / "orchestrator" / ACTIVE_RUN_FILE
    if not path.exists():
        return None, None
    data = read_json(path, None)
    if not isinstance(data, dict):
        return None, f"active-run marker is unreadable: {path}"
    try:
        pid = int(data["pid"])
    except (KeyError, TypeError, ValueError):
        return None, f"active-run marker has no valid pid: {path}"
    try:
        pgid = int(data["pgid"]) if data.get("pgid") is not None else None
    except (TypeError, ValueError):
        pgid = None
    try:
        starttime = (
            int(data["pid_starttime"])
            if data.get("pid_starttime") is not None
            else None
        )
    except (TypeError, ValueError):
        starttime = None
    try:
        create_time = (
            float(data["pid_create_time"])
            if data.get("pid_create_time") is not None
            else None
        )
    except (TypeError, ValueError):
        create_time = None
    return (
        ActiveMarker(
            path=path,
            hostname=str(data.get("hostname") or ""),
            pid=pid,
            pgid=pgid,
            starttime=starttime,
            create_time=create_time,
        ),
        None,
    )


def _read_panels_marker(root: Path) -> tuple[PanelMarker | None, str | None]:
    path = root / "orchestrator" / PANELS_FILE
    if not path.exists():
        return None, None
    data = read_json(path, None)
    if not isinstance(data, dict):
        return None, f"panels marker is unreadable: {path}"
    entries = data.get("panels")
    if not isinstance(entries, list):
        return None, f"panels marker has no panel list: {path}"
    launcher = data.get("launcher")
    return (
        PanelMarker(
            hostname=str(data.get("hostname") or ""),
            root=str(data.get("root") or ""),
            entries=[e for e in entries if isinstance(e, dict)],
            launcher=launcher if isinstance(launcher, dict) else None,
        ),
        None,
    )


def _state_running(root: Path) -> list[dict]:
    state = read_json(root / "orchestrator" / "state.json", {})
    if not isinstance(state, dict):
        return []
    running = state.get("running")
    if not isinstance(running, list):
        return []
    return [entry for entry in running if isinstance(entry, dict)]


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def _scan_core_targets(
    table: Mapping[int, ProcessInfo],
    root: Path,
    config_path: Path | None,
    self_chain: set[int],
) -> tuple[list[Target], list[Target]]:
    cores: list[Target] = []
    launchers: list[Target] = []
    for info in table.values():
        if info.pid <= 1 or info.pid in self_chain or not info.alive:
            continue
        if not is_python_cmdline(info.cmdline):
            continue
        if has_module(info.cmdline, "orchestrator.stop"):
            continue
        if has_module(info.cmdline, "orchestrator.run"):
            if cmdline_scope_match(info.cmdline, root, config_path):
                cores.append(_target_from_info("core", info, "scan"))
        elif has_module(info.cmdline, "orchestrator.launch"):
            if cmdline_scope_match(info.cmdline, root, config_path):
                launchers.append(_target_from_info("launcher", info, "scan"))
    return cores, launchers


def _scan_panel_targets(
    table: Mapping[int, ProcessInfo],
    root: Path,
    config: OrchestratorConfig | None,
    config_path: Path | None,
    self_chain: set[int],
) -> list[Target]:
    found: list[Target] = []
    storage = config.study.storage if config is not None else ""
    for info in table.values():
        if info.pid <= 1 or info.pid in self_chain or not info.alive:
            continue
        cmdline = info.cmdline
        if not cmdline:
            continue
        if has_module(cmdline, "orchestrator.stop"):
            continue
        if has_module(cmdline, "orchestrator.dashboard.resource"):
            if cmdline_scope_match(cmdline, root, config_path):
                found.append(_target_from_info("panel-resource", info, "scan"))
            continue
        is_hpo = has_module(cmdline, "optuna_dashboard") or (
            Path(cmdline[0]).name.lower().startswith("optuna-dashboard")
        )
        if is_hpo and storage and any(storage in str(part) for part in cmdline):
            found.append(_target_from_info("panel-hpo", info, "scan"))
    return found


def _marker_target(
    marker: ActiveMarker,
    info: ProcessInfo | None,
) -> Target:
    return Target(
        role="core",
        pid=marker.pid,
        pgid=marker.pgid,
        starttime=marker.starttime,
        create_time=marker.create_time,
        cmdline=info.cmdline if info is not None else (),
        source="marker",
    )


def _discover(
    root: Path,
    config: OrchestratorConfig | None,
    config_path: Path | None,
    *,
    table: Mapping[int, ProcessInfo] | None = None,
    self_chain: set[int] | None = None,
    force: bool = False,
) -> Discovery:
    processes = dict(table) if table is not None else snapshot_processes()
    chain = set(self_chain) if self_chain is not None else self_and_ancestors()
    discovery = Discovery(root=root, table=processes, self_chain=chain)

    marker, marker_error = _read_active_marker(root)
    discovery.marker = marker
    if marker_error:
        discovery.warnings.append(marker_error)

    marker_valid = False
    marker_mismatch = False
    if marker is not None:
        if marker.hostname and marker.hostname != socket.gethostname():
            discovery.fatal = (
                f"active-run marker belongs to host {marker.hostname!r}, "
                f"not this host {socket.gethostname()!r}; refusing to signal "
                f"a remote process (marker={marker.path})"
            )
            return discovery
        if marker.pid in chain:
            marker_mismatch = True
            discovery.warnings.append(
                "active-run marker points at this stop process or one of its "
                "ancestors; refusing to signal it"
            )
        info = _lookup_info(
            marker.pid,
            processes,
            need_create_time=(
                marker.starttime is None and marker.create_time is not None
            ),
        )
        if marker.pid not in chain and info is not None and info.alive:
            target = _marker_target(marker, info)
            if _same_target(target, info):
                marker_valid = True
                discovery.core.append(target)
            else:
                marker_mismatch = True
                discovery.warnings.append(
                    f"active-run marker pid {marker.pid} exists but its start time "
                    f"does not match; refusing to kill that pid (marker={marker.path}). "
                    "The pid was probably reused."
                )
        else:
            discovery.warnings.append(
                f"active-run marker pid {marker.pid} is not alive; "
                f"marker is stale ({marker.path})"
            )

    if marker_mismatch and not force:
        # Do not fall back to a broad scan when the authoritative marker points
        # at a reused PID; --force is the explicit opt-in.
        discovery.warnings.append(
            "skipping fallback scan because the marker points at a reused pid; "
            "use --force to scan for a different live core"
        )
        discovery.unsafe_reason = (
            "active-run marker pid identity mismatch; refusing to kill it. "
            "Use --force only after confirming the marker is stale."
        )
    else:
        cores, launchers = _scan_core_targets(processes, root, config_path, chain)
        discovery.launchers = launchers
        if not marker_valid:
            if len(cores) > 1:
                discovery.warnings.append(
                    "multiple candidate cores matched the fallback scan: "
                    + ", ".join(str(t.pid) for t in cores)
                )
            for target in cores:
                if target.pid is not None and target.pid not in {
                    t.pid for t in discovery.core
                }:
                    discovery.core.append(target)

    if not discovery.core and discovery.launchers:
        # A launcher-only match: inspect its descendants for the core.
        launcher_pids = {t.pid for t in discovery.launchers if t.pid is not None}
        for pid in descendants(launcher_pids, processes, chain):
            info = processes.get(pid)
            if info is None or not info.alive:
                continue
            if not is_python_cmdline(info.cmdline):
                continue
            if has_module(info.cmdline, "orchestrator.run") and cmdline_scope_match(
                info.cmdline, root, config_path
            ):
                discovery.core.append(_target_from_info("core", info, "scan-tree"))

    # The launcher is usually the core's immediate parent. This works even
    # when the launcher command line only contains a config path and the stop
    # command was given --root (so a scope scan would miss it).
    known_launcher_pids = {t.pid for t in discovery.launchers if t.pid is not None}
    for core_target in list(discovery.core):
        if core_target.pid is None:
            continue
        core_info = processes.get(core_target.pid)
        if core_info is None:
            continue
        parent = processes.get(core_info.ppid)
        if (
            parent is not None
            and parent.pid not in chain
            and is_python_cmdline(parent.cmdline)
            and has_module(parent.cmdline, "orchestrator.launch")
            and parent.pid not in known_launcher_pids
        ):
            discovery.launchers.append(
                _target_from_info("launcher", parent, "parent")
            )
            known_launcher_pids.add(parent.pid)

    core_pids = {t.pid for t in discovery.core if t.pid is not None}
    core_pgids = {t.pgid for t in discovery.core if t.pgid is not None}
    launcher_pids = {t.pid for t in discovery.launchers if t.pid is not None}
    launcher_pgids = {t.pgid for t in discovery.launchers if t.pgid is not None}
    forbidden_pgids = core_pgids | launcher_pgids | chain

    desc_pids = descendants(core_pids, processes, chain) if core_pids else set()
    known_pids = set(core_pids) | set(launcher_pids)

    # State.json is the second source of truth for trials: it contains their
    # pid/pgid/starttime even after the core has died and children were
    # reparented.
    group_targets: dict[int, Target] = {}
    for entry in _state_running(root):
        task_id = str(entry.get("task_id") or "") or None
        try:
            pid = int(entry.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        try:
            pgid = int(entry["pgid"]) if entry.get("pgid") is not None else None
        except (TypeError, ValueError):
            pgid = None
        try:
            starttime = (
                int(entry["pid_starttime"])
                if entry.get("pid_starttime") is not None
                else None
            )
        except (TypeError, ValueError):
            starttime = None
        try:
            create_time = (
                float(entry["pid_create_time"])
                if entry.get("pid_create_time") is not None
                else None
            )
        except (TypeError, ValueError):
            create_time = None
        command = tuple(str(part) for part in (entry.get("command") or []))

        info = _lookup_info(
            pid,
            processes,
            need_create_time=(starttime is None and create_time is not None),
        )
        individual: Target | None = None
        if pid > 0 and pid not in chain and info is not None and info.alive:
            target = Target(
                role="trial",
                pid=pid,
                pgid=pgid,
                starttime=starttime,
                create_time=create_time,
                cmdline=info.cmdline,
                source="state",
                task_id=task_id,
            )
            if starttime is not None or create_time is not None:
                if _same_target(target, info):
                    individual = target
                else:
                    discovery.warnings.append(
                        f"state pid {pid} for {task_id or 'task'} does not match "
                        "its recorded start time; skipping it"
                    )
            elif pid in desc_pids:
                individual = Target(
                    role="trial",
                    pid=pid,
                    pgid=info.pgid,
                    starttime=info.starttime,
                    create_time=info.create_time,
                    cmdline=info.cmdline,
                    source="state+snapshot",
                    task_id=task_id,
                )
            elif command and tuple(info.cmdline) == command:
                individual = Target(
                    role="trial",
                    pid=pid,
                    pgid=info.pgid,
                    starttime=info.starttime,
                    create_time=info.create_time,
                    cmdline=info.cmdline,
                    source="state-cmdline",
                    task_id=task_id,
                )
            else:
                discovery.warnings.append(
                    f"state pid {pid} for {task_id or 'task'} has no usable "
                    "identity; skipping it"
                )

        if individual is not None:
            if individual.pid is not None and individual.pid not in known_pids:
                discovery.trials.append(individual)
                known_pids.add(individual.pid)
            if individual.pgid is not None:
                forbidden_pgids.add(individual.pgid)

        if _safe_pgid(pgid, chain, forbidden_pgids - ({pgid} if pgid else set())):
            members = group_members(pgid, processes, chain)
            all_members = group_members(pgid, processes, set())
            if members and not (all_members & chain):
                group_targets.setdefault(
                    int(pgid),
                    Target(
                        role="trial-group",
                        pid=None,
                        pgid=int(pgid),
                        source="state",
                        task_id=task_id,
                        group_only=True,
                    ),
                )

    discovery.groups = sorted(
        group_targets.values(), key=lambda t: (t.pgid or 0)
    )

    # Descendants captured before the core is signalled. They are the fallback
    # if the core is SIGKILLed and children are reparented to init.
    for pid in sorted(desc_pids):
        if pid in known_pids or pid in chain:
            continue
        info = processes.get(pid)
        if info is None or not info.alive:
            continue
        discovery.trials.append(
            Target(
                role="descendant",
                pid=info.pid,
                pgid=info.pgid,
                starttime=info.starttime,
                create_time=info.create_time,
                cmdline=info.cmdline,
                source="snapshot",
            )
        )
        known_pids.add(pid)

    # Panels: marker first, then a narrow cmdline scan as a fallback.
    panel_marker, panel_error = _read_panels_marker(root)
    if panel_error:
        discovery.warnings.append(panel_error)
    panel_pids: set[int] = set()
    if panel_marker is not None:
        if panel_marker.hostname and panel_marker.hostname != socket.gethostname():
            discovery.warnings.append(
                f"panels marker belongs to host {panel_marker.hostname!r}; "
                "ignoring it on this host"
            )
            panel_marker = None
        elif panel_marker.root and Path(panel_marker.root).resolve() != root.resolve():
            discovery.warnings.append(
                f"panels marker root {panel_marker.root!r} does not match {root}; "
                "ignoring it"
            )
            panel_marker = None

    if panel_marker is not None and panel_marker.launcher:
        entry = panel_marker.launcher
        try:
            lpid = int(entry.get("pid"))
        except (TypeError, ValueError):
            lpid = 0
        if lpid > 1 and lpid not in chain:
            info = _lookup_info(
                lpid,
                processes,
                need_create_time=(
                    entry.get("pid_starttime") is None
                    and entry.get("pid_create_time") is not None
                ),
            )
            if info is not None and info.alive:
                target = Target(
                    role="launcher",
                    pid=lpid,
                    pgid=(
                        int(entry["pgid"])
                        if entry.get("pgid") is not None
                        else info.pgid
                    ),
                    starttime=(
                        int(entry["pid_starttime"])
                        if entry.get("pid_starttime") is not None
                        else None
                    ),
                    create_time=(
                        float(entry["pid_create_time"])
                        if entry.get("pid_create_time") is not None
                        else None
                    ),
                    cmdline=info.cmdline,
                    source="panels-marker",
                )
                if _same_target(target, info) and lpid not in {
                    t.pid for t in discovery.launchers if t.pid is not None
                }:
                    discovery.launchers.append(target)

    if panel_marker is not None:
        for entry in panel_marker.entries:
            try:
                pid = int(entry.get("pid"))
            except (TypeError, ValueError):
                continue
            if pid <= 1 or pid in chain or pid in control_pids(discovery):
                continue
            kind = str(entry.get("kind") or "panel")
            info = _lookup_info(
                pid,
                processes,
                need_create_time=(
                    entry.get("pid_starttime") is None
                    and entry.get("pid_create_time") is not None
                ),
            )
            if info is None or not info.alive:
                continue
            target = Target(
                role=f"panel-{kind}",
                pid=pid,
                pgid=(
                    int(entry["pgid"]) if entry.get("pgid") is not None else info.pgid
                ),
                starttime=(
                    int(entry["pid_starttime"])
                    if entry.get("pid_starttime") is not None
                    else None
                ),
                create_time=(
                    float(entry["pid_create_time"])
                    if entry.get("pid_create_time") is not None
                    else None
                ),
                cmdline=info.cmdline,
                source="marker",
            )
            if _same_target(target, info):
                discovery.panels.append(target)
                panel_pids.add(pid)
            else:
                discovery.warnings.append(
                    f"panels marker pid {pid} does not match its recorded start "
                    "time; skipping it (pid probably reused)"
                )

    if not discovery.panels:
        for target in _scan_panel_targets(
            processes, root, config, config_path, chain
        ):
            if target.pid is not None and target.pid not in control_pids(discovery):
                discovery.panels.append(target)
                panel_pids.add(target.pid)

    return discovery


def control_pids(discovery: Discovery) -> set[int]:
    return {
        t.pid
        for t in discovery.core + discovery.launchers + discovery.panels
        if t.pid is not None
    }


# ---------------------------------------------------------------------------
# Signalling
# ---------------------------------------------------------------------------


def _group_contains_self(pgid: int) -> bool:
    """Refuse killpg if any member is this process or an ancestor."""
    members = group_members(pgid, snapshot_processes(), set())
    return bool(set(members) & self_and_ancestors())


def _signal_targets(targets: Iterable[Target], sig: int, *, quiet: bool = False) -> None:
    for target in targets:
        if target.group_only:
            if target.pgid is None:
                continue
            if os.name != "posix":
                continue
            if _group_contains_self(target.pgid):
                print(
                    f"WARNING: refusing to signal pgid {target.pgid}: it "
                    "contains this stop process or an ancestor",
                    file=sys.stderr,
                )
                continue
            if not quiet:
                print(f"  {sig.name} {target.label} pgid={target.pgid}")
            signal_group(target.pgid, sig)
            continue
        if target.pid is None:
            continue
        if not _target_alive(target):
            continue
        if not quiet:
            print(f"  {sig.name} {target.label} pid={target.pid}")
        signal_pid(target.pid, sig)


def _wait_targets(targets: Iterable[Target], timeout_s: float) -> set[Target]:
    pending = [t for t in targets if _target_alive(t)]
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while pending and time.monotonic() < deadline:
        time.sleep(0.1)
        pending = [t for t in pending if _target_alive(t)]
    return set(pending)


def _terminate_targets(targets: Iterable[Target], grace_s: float) -> set[Target]:
    items = [t for t in targets if _target_alive(t)]
    if not items:
        return set()
    _signal_targets(items, SIGTERM)
    remaining = _wait_targets(items, grace_s)
    if remaining:
        _signal_targets(sorted(remaining, key=lambda t: (t.role, t.pid or 0)), SIGKILL)
        _wait_targets(remaining, 2.0)
    return {t for t in remaining if _target_alive(t)}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # exit 1 per the documented contract
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr)
        raise SystemExit(1)


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        description="Stop a detached orchestrator core (SIGTERM == Ctrl+C)",
        epilog=(
            "Exit codes: 0 clean/already stopped, 1 argument or confirmation "
            "error, 2 residual processes or unsafe marker.\n"
            "On Windows SIGTERM is forceful; use --via-file for a graceful "
            "core shutdown."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config", help="experiment JSON/YAML config")
    parser.add_argument("--root", help="experiment root (wins over --config)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="only list the processes that would be stopped",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="skip the interactive confirmation",
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=30.0,
        help="seconds to wait for the core after the first trigger (default 30)",
    )
    parser.add_argument(
        "--keep-panels",
        action="store_true",
        help="stop the core and trials but leave 8010/8011 dashboards running",
    )
    parser.add_argument(
        "--via-file",
        action="store_true",
        help="write <root>/orchestrator/stop instead of sending SIGTERM first",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "allow a fallback scan when the active-run marker points to a "
            "reused PID; PID identity checks are still enforced"
        ),
    )
    return parser


def _resolve_scope(args: argparse.Namespace) -> tuple[Path, OrchestratorConfig | None, Path | None]:
    if args.config and args.root:
        print(
            "WARNING: both --config and --root were given; --root wins",
            file=sys.stderr,
        )
    if args.root:
        root = Path(args.root).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"experiment root is not a directory: {root}")
        return root, None, None
    if not args.config:
        raise ValueError("either --config or --root is required")
    config_path = Path(args.config).expanduser().resolve()
    if not config_path.is_file():
        raise ValueError(f"config file not found: {config_path}")
    config = load_config(config_path)
    return config.experiment_root, config, config_path


def _print_plan(discovery: Discovery, *, keep_panels: bool) -> None:
    rows: list[Target] = []
    rows.extend(discovery.core)
    rows.extend(discovery.launchers)
    rows.extend(discovery.trials)
    rows.extend(discovery.groups)
    if not keep_panels:
        rows.extend(discovery.panels)
    if not rows:
        print(f"No live orchestrator processes found for {discovery.root}")
        return
    print(f"Stop plan for {discovery.root}:")
    print(f"  {'ROLE':<18} {'PID':>8} {'PGID':>8} {'STARTTIME':>12}  COMMAND")
    for target in rows:
        pid = "-" if target.pid is None else str(target.pid)
        pgid = "-" if target.pgid is None else str(target.pgid)
        start = "-" if target.starttime is None else str(target.starttime)
        cmd = " ".join(target.cmdline)
        if len(cmd) > 100:
            cmd = cmd[:97] + "..."
        print(f"  {target.label:<18} {pid:>8} {pgid:>8} {start:>12}  {cmd}")
    if discovery.launchers and not discovery.core:
        print(
            "  launcher detected; if no core pid is found, a stop file will "
            "be written for the launcher/core"
        )
    if keep_panels and discovery.panels:
        print(
            f"  --keep-panels: leaving {len(discovery.panels)} panel process(es) running"
        )


def _write_keep_panels(root: Path) -> Path:
    path = root / "orchestrator" / KEEP_PANELS_FILE
    atomic_write_json(path, {"requested_at": time.time()})
    return path


def _finish_keep_marker(root: Path, launchers_alive: bool) -> None:
    path = root / "orchestrator" / KEEP_PANELS_FILE
    if not path.exists():
        return
    if launchers_alive:
        # Give launch.py a chance to consume the marker in its finally block.
        deadline = time.monotonic() + KEEP_MARKER_WAIT_S
        while path.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
    try:
        path.unlink()
    except OSError:
        pass


def _residual(discovery: Discovery, targets: Iterable[Target]) -> list[Target]:
    return [t for t in targets if _target_alive(t)]


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.wait < 0:
        print("error: --wait must be >= 0", file=sys.stderr)
        return 1
    try:
        root, config, config_path = _resolve_scope(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    discovery = _discover(
        root,
        config,
        config_path,
        force=args.force,
    )
    for warning in discovery.warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    if discovery.fatal:
        print(f"ERROR: {discovery.fatal}", file=sys.stderr)
        return 2

    if args.dry_run:
        _print_plan(discovery, keep_panels=args.keep_panels)
        _print_marker_state(discovery, root)
        if discovery.unsafe_reason:
            print(f"ERROR: {discovery.unsafe_reason}", file=sys.stderr)
            return 2
        return 0
    if discovery.unsafe_reason:
        print(f"ERROR: {discovery.unsafe_reason}", file=sys.stderr)
        return 2

    stop_targets = (
        discovery.core
        + discovery.trials
        + discovery.groups
        + ([] if args.keep_panels else discovery.panels)
    )
    # With --keep-panels, a launcher that only owns panels is not a stop
    # target; do not wait for it or write a stop file.
    if not stop_targets and (not discovery.launchers or args.keep_panels):
        if args.keep_panels and discovery.panels:
            print(
                f"Core is already stopped; {len(discovery.panels)} panel "
                "process(es) left running (--keep-panels)."
            )
        else:
            print(f"Already stopped: no live orchestrator processes for {root}")
        _print_marker_state(discovery, root)
        return 0

    _print_plan(discovery, keep_panels=args.keep_panels)
    if not args.yes:
        if not sys.stdin.isatty():
            print(
                "ERROR: refusing to stop without --yes in a non-interactive "
                "session",
                file=sys.stderr,
            )
            return 1
        answer = input("Stop these processes? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Cancelled.")
            return 1

    keep_path: Path | None = None
    if args.keep_panels and (discovery.core or discovery.launchers):
        try:
            keep_path = _write_keep_panels(root)
        except OSError as exc:
            print(f"ERROR: could not write keep-panels marker: {exc}", file=sys.stderr)
            return 2
        print(f"Wrote keep-panels marker: {keep_path}")

    trigger_file = root / "orchestrator" / STOP_FILE
    core_remaining: set[Target] = set()
    if discovery.core:
        if args.via_file:
            try:
                atomic_write_json(trigger_file, {"requested_at": time.time()})
            except OSError as exc:
                print(f"ERROR: could not write stop file: {exc}", file=sys.stderr)
                if keep_path is not None:
                    _finish_keep_marker(root, launchers_alive=False)
                return 2
            print(f"Wrote stop file: {trigger_file}")
            core_remaining = _wait_targets(discovery.core, args.wait)
            if core_remaining:
                print(
                    f"Core still alive after {args.wait:g}s; escalating to SIGKILL"
                )
                _signal_targets(sorted(core_remaining, key=lambda t: t.pid or 0), SIGKILL)
                core_remaining = _wait_targets(core_remaining, 2.0)
        else:
            _signal_targets(discovery.core, SIGTERM)
            core_remaining = _wait_targets(discovery.core, args.wait)
            if core_remaining:
                print(f"Core still alive after {args.wait:g}s; escalating to SIGKILL")
                _signal_targets(sorted(core_remaining, key=lambda t: t.pid or 0), SIGKILL)
                core_remaining = _wait_targets(core_remaining, 2.0)
    elif discovery.launchers:
        try:
            atomic_write_json(trigger_file, {"requested_at": time.time()})
        except OSError as exc:
            print(f"ERROR: could not write stop file: {exc}", file=sys.stderr)
            if keep_path is not None:
                _finish_keep_marker(root, launchers_alive=True)
            return 2
        print(
            f"No core pid found; wrote stop file for the launcher/core: {trigger_file}"
        )
        # Only wait for the launcher when it is the sole remaining target. If
        # trials/panels are known, waiting would hang for an --only-panels
        # launcher (it exits only after its panels die).
        other_targets = bool(
            discovery.trials
            or discovery.groups
            or (discovery.panels and not args.keep_panels)
        )
        if not other_targets:
            # The launcher exits when its core exits; this is the safest proxy
            # when the core itself did not match the fallback scan.
            launcher_remaining = _wait_targets(discovery.launchers, args.wait)
            if launcher_remaining:
                print(
                    "ERROR: the launcher/core did not exit after the stop file; "
                    "not killing trials or the launcher while the core may still "
                    "be alive. Check core.log and re-run.",
                    file=sys.stderr,
                )
                if keep_path is not None:
                    _finish_keep_marker(root, launchers_alive=True)
                return 2
        else:
            print(
                "No live core matched; proceeding with the known trial/panel "
                "targets."
            )
        # A last scan can still catch a core left behind by the launcher.
        cores, _ = _scan_core_targets(
            snapshot_processes(), root, config_path, discovery.self_chain
        )
        if cores:
            discovery.core.extend(cores)
            core_remaining = _wait_targets(cores, args.wait)
            if core_remaining:
                print(
                    f"Core still alive after {args.wait:g}s; escalating to SIGKILL"
                )
                _signal_targets(
                    sorted(core_remaining, key=lambda t: t.pid or 0), SIGKILL
                )
                core_remaining = _wait_targets(core_remaining, 2.0)

    if core_remaining:
        print(
            "ERROR: the core did not exit; not killing trials while the core "
            "may still respawn them. Re-run or investigate the core.",
            file=sys.stderr,
        )
        if keep_path is not None:
            _finish_keep_marker(root, launchers_alive=False)
        return 2

    remaining: list[Target] = []
    # Re-snapshot through _target_alive(); state/descendants were captured
    # before the core was signalled, so reparenting does not lose them. This
    # also covers the orphan case where the core is already dead.
    remaining.extend(
        _terminate_targets(
            discovery.trials + discovery.groups,
            grace_s=DESCENDANT_GRACE_S,
        )
    )

    if not args.keep_panels:
        remaining.extend(_terminate_targets(discovery.panels, grace_s=DESCENDANT_GRACE_S))

    # If the launcher is still alive after the core/panels are gone, stop it.
    if not args.keep_panels and discovery.launchers:
        remaining.extend(_terminate_targets(discovery.launchers, grace_s=5.0))

    if keep_path is not None:
        launchers_alive = any(_target_alive(t) for t in discovery.launchers)
        _finish_keep_marker(root, launchers_alive=launchers_alive)

    all_targets = (
        discovery.core
        + discovery.trials
        + discovery.groups
        + ([] if args.keep_panels else discovery.panels)
    )
    residual = _residual(discovery, all_targets)
    if residual:
        print("ERROR: residual processes:", file=sys.stderr)
        for target in residual:
            print(
                f"  {target.label} pid={target.pid} pgid={target.pgid} "
                f"cmd={' '.join(target.cmdline)[:120]}",
                file=sys.stderr,
            )
        return 2

    if not args.keep_panels and discovery.panels:
        try:
            (root / "orchestrator" / PANELS_FILE).unlink()
        except OSError:
            pass
    print("Stopped." if discovery.core else "Stopped (nothing left to signal).")
    _print_marker_state(discovery, root)
    return 0


def _print_marker_state(discovery: Discovery, root: Path) -> None:
    marker_path = root / "orchestrator" / ACTIVE_RUN_FILE
    if not marker_path.exists():
        return
    if any(_target_alive(target) for target in discovery.core):
        return
    print(
        f"WARNING: active-run marker still exists: {marker_path}. "
        "The core did not remove it (forced stop or crash). The next "
        "`python -m orchestrator.run` may refuse to start; use --force "
        "after confirming no core is running.",
        file=sys.stderr,
    )


if __name__ == "__main__":
    sys.exit(main())
