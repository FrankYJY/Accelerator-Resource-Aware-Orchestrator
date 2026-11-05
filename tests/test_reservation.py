from __future__ import annotations

from orchestrator.scheduler.reservation import ResourceLedger
from orchestrator.types import ResourceDemand

GIB = 1024**3


def test_reservation_capacity_and_release() -> None:
    ledger = ResourceLedger()
    demand = ResourceDemand(host_mem_bytes=4 * GIB, vram_bytes=2 * GIB)

    assert ledger.try_acquire(
        task_id="t1",
        device_id="d0",
        demand=demand,
        host_capacity=8 * GIB,
        vram_capacity=4 * GIB,
    ) == (True, False)
    assert ledger.host_reserved == 4 * GIB
    assert ledger.vram_reserved("d0") == 2 * GIB

    assert ledger.try_acquire(
        task_id="t2",
        device_id="d0",
        demand=demand,
        host_capacity=7 * GIB,
        vram_capacity=4 * GIB,
    ) == (False, False)

    assert ledger.release("t1") is True
    assert ledger.release("t1") is False
    assert ledger.host_reserved == 0


def test_forced_reservation_marks_overcommit_and_blocks_normals() -> None:
    ledger = ResourceLedger()
    demand = ResourceDemand(host_mem_bytes=6 * GIB, vram_bytes=3 * GIB)

    acquired, over = ledger.try_acquire(
        task_id="cold",
        device_id="d0",
        demand=demand,
        host_capacity=4 * GIB,
        vram_capacity=2 * GIB,
        force=True,
    )
    assert acquired is True
    assert over is True
    assert ledger.is_overcommitted() is True

    # A normal task cannot fit while the forced reservation is active.
    assert ledger.can_acquire(
        task_id="normal",
        device_id="d0",
        demand=ResourceDemand(host_mem_bytes=1, vram_bytes=1),
        host_capacity=4 * GIB,
        vram_capacity=2 * GIB,
    ) is False
    ledger.release("cold")
    assert ledger.is_overcommitted() is False


def test_observed_peak_raises_reservation_only() -> None:
    ledger = ResourceLedger()
    ledger.try_acquire(
        task_id="t1",
        device_id="d0",
        demand=ResourceDemand(host_mem_bytes=2 * GIB, vram_bytes=1 * GIB),
        host_capacity=8 * GIB,
        vram_capacity=4 * GIB,
    )
    ledger.raise_observed("t1", host_bytes=6 * GIB, vram_bytes=3 * GIB)
    assert ledger.host_reserved == 6 * GIB
    assert ledger.vram_reserved("d0") == 3 * GIB
    ledger.raise_observed("t1", host_bytes=1 * GIB, vram_bytes=1 * GIB)
    assert ledger.host_reserved == 6 * GIB
    assert ledger.vram_reserved("d0") == 3 * GIB


def test_cpu_device_ignores_vram_for_reservation() -> None:
    ledger = ResourceLedger()
    assert ledger.try_acquire(
        task_id="cpu-task",
        device_id="cpu",
        demand=ResourceDemand(host_mem_bytes=1 * GIB, vram_bytes=2 * GIB),
        host_capacity=8 * GIB,
        vram_capacity=0,
    ) == (True, False)
    assert ledger.vram_reserved("cpu") == 0
