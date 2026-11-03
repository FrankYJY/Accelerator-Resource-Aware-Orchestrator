from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from orchestrator.config import PidProbeConfig
from orchestrator.monitor import pid_probe
from orchestrator.monitor.pid_probe import ProbeAttempt, matching_probe_bytes, run_pid_probe
from orchestrator.types import DeviceInfo

GIB = 1024**3


class FakeGpu:
    available = True

    def device_memory(self, device_id: str) -> tuple[int, int]:
        return 0, 16 * GIB

    def process_memory(self, device_id: str) -> dict[int, int]:
        return {}


def _config(**updates: Any) -> PidProbeConfig:
    values = dict(
        enabled=True,
        attempts=3,
        required_matches=2,
        hold_s=1.0,
        timeout_s=2.0,
        memory_mib=16,
        python=None,
    )
    values.update(updates)
    return PidProbeConfig(**values)


def _device() -> DeviceInfo:
    return DeviceInfo(
        device_id="GPU-test",
        index=0,
        name="test-gpu",
        total_vram_bytes=16 * GIB,
        kind="cuda",
    )


def test_matching_probe_bytes_requires_nonzero() -> None:
    assert matching_probe_bytes([1, 2], {1: 0, 2: 512}) == (True, 512)
    assert matching_probe_bytes([1], {1: 0}) == (False, 0)
    assert matching_probe_bytes([9], {1: 512}) == (False, 0)


def test_probe_requires_enough_matches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    results = [
        ProbeAttempt("matched", matched_bytes=1, pids=[1]),
        ProbeAttempt("matched", matched_bytes=1, pids=[2]),
        ProbeAttempt("inconclusive", reason="probe failed to start"),
    ]

    def fake_probe(**kwargs: Any) -> ProbeAttempt:
        return results.pop(0)

    monkeypatch.setattr(pid_probe, "_run_one_probe", fake_probe)
    state = run_pid_probe(
        gpu=FakeGpu(),  # type: ignore[arg-type]
        devices=[_device()],
        config=_config(),
    )
    assert state.mode == "pid"
    snapshot = state.snapshot()
    assert snapshot["matched"] == 2
    assert snapshot["inconclusive"] == 1
    assert snapshot["mismatches"] == 0


def test_probe_mismatch_forces_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    results = [
        ProbeAttempt("matched", matched_bytes=1, pids=[1]),
        ProbeAttempt("mismatch", reason="PID not visible"),
    ]

    def fake_probe(**kwargs: Any) -> ProbeAttempt:
        return results.pop(0)

    monkeypatch.setattr(pid_probe, "_run_one_probe", fake_probe)
    state = run_pid_probe(
        gpu=FakeGpu(),  # type: ignore[arg-type]
        devices=[_device()],
        config=_config(),
    )
    assert state.mode == "unknown"
    assert state.snapshot()["mismatches"] == 1


def test_probe_all_inconclusive_stays_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_probe(**kwargs: Any) -> ProbeAttempt:
        return ProbeAttempt("inconclusive", reason="torch unavailable")

    monkeypatch.setattr(pid_probe, "_run_one_probe", fake_probe)
    state = run_pid_probe(
        gpu=FakeGpu(),  # type: ignore[arg-type]
        devices=[_device()],
        config=_config(),
    )
    assert state.mode == "unknown"
    assert state.snapshot()["matched"] == 0


def test_probe_disabled_does_not_spawn() -> None:
    state = run_pid_probe(
        gpu=FakeGpu(),  # type: ignore[arg-type]
        devices=[_device()],
        config=_config(enabled=False),
    )
    assert state.mode == "unknown"
    assert state.snapshot()["reason"] == "pid probe disabled"
