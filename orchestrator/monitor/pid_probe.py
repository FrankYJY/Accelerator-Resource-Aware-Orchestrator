from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import PidProbeConfig
from ..types import DeviceInfo
from ..utils import kill_process_tree
from .gpu import GpuBackend

logger = logging.getLogger(__name__)

_PROBE_SCRIPT = r"""
import json
import os
import pathlib
import time

import torch

if not torch.cuda.is_available():
    raise SystemExit("CUDA is not available")

torch.cuda.init()
size_mib = max(1, int(os.environ.get("ORCH_PID_PROBE_MIB", "256")))
tensor = torch.empty(size_mib * 1024 * 1024, dtype=torch.uint8, device="cuda")
tensor.fill_(1)
torch.cuda.synchronize()
pathlib.Path(os.environ["ORCH_PID_PROBE_READY"]).write_text(
    json.dumps({"pid": os.getpid()}), encoding="utf-8"
)
time.sleep(max(0.1, float(os.environ.get("ORCH_PID_PROBE_HOLD_S", "5"))))
"""


@dataclass
class ProbeAttempt:
    status: str  # matched | mismatch | inconclusive
    reason: str = ""
    pids: list[int] = field(default_factory=list)
    matched_bytes: int = 0


class VramAttributionState:
    """Global, run-scoped VRAM attribution decision."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {
            "mode": "unknown",
            "reason": "not_run",
            "verified_at": None,
            "probe_attempts": 0,
            "matched": 0,
            "mismatches": 0,
            "inconclusive": 0,
            "device_id": None,
        }

    def _set(self, mode: str, reason: str, **updates: Any) -> None:
        with self._lock:
            self._data.update(updates)
            self._data["mode"] = mode
            self._data["reason"] = reason
            if mode == "pid":
                self._data["verified_at"] = time.time()

    @property
    def mode(self) -> str:
        with self._lock:
            return str(self._data["mode"])

    def is_pid_mode(self) -> bool:
        return self.mode == "pid"

    def mark_pid(
        self,
        *,
        matched: int,
        attempts: int,
        mismatches: int,
        inconclusive: int,
        device_id: str,
    ) -> None:
        self._set(
            "pid",
            "probe matched",
            matched=matched,
            probe_attempts=attempts,
            mismatches=mismatches,
            inconclusive=inconclusive,
            device_id=device_id,
        )

    def mark_unknown(
        self,
        reason: str,
        *,
        matched: int = 0,
        attempts: int = 0,
        mismatches: int = 0,
        inconclusive: int = 0,
        device_id: str | None = None,
    ) -> None:
        self._set(
            "unknown",
            reason,
            matched=matched,
            probe_attempts=attempts,
            mismatches=mismatches,
            inconclusive=inconclusive,
            device_id=device_id,
        )

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data)


def matching_probe_bytes(
    probe_pids: list[int], process_memory: dict[int, int]
) -> tuple[bool, int]:
    """Return (matched, bytes) for probe PIDs present in NVML with used > 0."""
    matched = [
        int(process_memory[pid])
        for pid in probe_pids
        if pid in process_memory and int(process_memory[pid]) > 0
    ]
    return bool(matched), sum(matched)


def _process_tree(pid: int) -> list[int]:
    try:
        import psutil

        root = psutil.Process(pid)
        children = root.children(recursive=True)
        return [pid] + [child.pid for child in children]
    except Exception:
        return []


def _select_probe_device(
    gpu: GpuBackend, devices: list[DeviceInfo]
) -> DeviceInfo | None:
    candidates: list[tuple[int, DeviceInfo]] = []
    for device in devices:
        if device.kind != "cuda":
            continue
        memory = gpu.device_memory(device.device_id)
        if memory is not None:
            used, total = memory
        else:
            used, total = device.used_vram_bytes, device.total_vram_bytes
        if total <= 0:
            continue
        candidates.append((max(0, int(total) - int(used)), device))
    if not candidates:
        return None
    # Most free first; deterministic device index tie-break.
    return max(candidates, key=lambda item: (item[0], -item[1].index))[1]


def _run_one_probe(
    *,
    gpu: GpuBackend,
    device: DeviceInfo,
    config: PidProbeConfig,
    python: str,
) -> ProbeAttempt:
    with tempfile.TemporaryDirectory(prefix="orch-pid-probe-") as tmp:
        ready_path = Path(tmp) / "ready.json"
        env = os.environ.copy()
        env["CUDA_VISIBLE_DEVICES"] = device.device_id
        env["ORCH_PID_PROBE_READY"] = str(ready_path)
        env["ORCH_PID_PROBE_MIB"] = str(config.memory_mib)
        env["ORCH_PID_PROBE_HOLD_S"] = str(config.hold_s)
        env.pop("ASCEND_RT_VISIBLE_DEVICES", None)

        popen_kwargs: dict[str, Any] = {
            "env": env,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "text": True,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        else:
            popen_kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )

        try:
            proc = subprocess.Popen([python, "-c", _PROBE_SCRIPT], **popen_kwargs)
        except OSError as exc:
            return ProbeAttempt("inconclusive", f"probe spawn failed: {exc}")

        ready = False
        matched = False
        matched_bytes = 0
        pids: list[int] = []
        deadline = time.monotonic() + float(config.timeout_s)
        try:
            while time.monotonic() < deadline:
                if ready_path.exists():
                    ready = True
                if ready:
                    pids = _process_tree(proc.pid)
                    try:
                        process_memory = gpu.process_memory(device.device_id)
                    except Exception:
                        process_memory = {}
                    matched, matched_bytes = matching_probe_bytes(pids, process_memory)
                    if matched:
                        break
                if proc.poll() is not None:
                    break
                time.sleep(0.1)

            if matched:
                return ProbeAttempt("matched", "probe PID visible in NVML", pids, matched_bytes)
            if ready:
                return ProbeAttempt(
                    "mismatch",
                    "probe allocated VRAM but its PID was not visible in NVML",
                    pids,
                    0,
                )
            return ProbeAttempt(
                "inconclusive",
                "probe did not report ready before exit/timeout",
                pids,
                0,
            )
        finally:
            if proc.poll() is None:
                kill_process_tree(proc.pid, grace_s=1.0)
            try:
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass


def run_pid_probe(
    *,
    gpu: GpuBackend | None,
    devices: list[DeviceInfo],
    config: PidProbeConfig,
) -> VramAttributionState:
    """Run the startup PID probe and return the run-scoped attribution state."""
    state = VramAttributionState()
    if not config.enabled:
        state.mark_unknown("pid probe disabled")
        return state
    if gpu is None or not gpu.available:
        state.mark_unknown("NVML/GPU unavailable")
        return state

    device = _select_probe_device(gpu, devices)
    if device is None:
        state.mark_unknown("no CUDA device with reported capacity")
        return state

    python = config.python or sys.executable
    matched = 0
    mismatches = 0
    inconclusive = 0
    last_reason = ""
    for _ in range(config.attempts):
        result = _run_one_probe(gpu=gpu, device=device, config=config, python=python)
        last_reason = result.reason
        if result.status == "matched":
            matched += 1
        elif result.status == "mismatch":
            mismatches += 1
            logger.warning("PID probe mismatch on %s: %s", device.device_id, result.reason)
            state.mark_unknown(
                result.reason,
                matched=matched,
                attempts=config.attempts,
                mismatches=mismatches,
                inconclusive=inconclusive,
                device_id=device.device_id,
            )
            return state
        else:
            inconclusive += 1
            logger.debug("PID probe inconclusive on %s: %s", device.device_id, result.reason)

    if matched >= config.required_matches and matched > 0:
        state.mark_pid(
            matched=matched,
            attempts=config.attempts,
            mismatches=mismatches,
            inconclusive=inconclusive,
            device_id=device.device_id,
        )
        logger.info(
            "PID VRAM attribution enabled: %s/%s probes matched on %s",
            matched,
            config.attempts,
            device.device_id,
        )
    else:
        state.mark_unknown(
            last_reason or "not enough matching probes",
            matched=matched,
            attempts=config.attempts,
            mismatches=mismatches,
            inconclusive=inconclusive,
            device_id=device.device_id,
        )
        logger.info(
            "PID VRAM attribution remains disabled: matched=%s attempts=%s inconclusive=%s",
            matched,
            config.attempts,
            inconclusive,
        )
    return state
