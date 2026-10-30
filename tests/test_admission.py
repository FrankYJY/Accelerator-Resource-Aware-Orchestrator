from __future__ import annotations

from orchestrator.config import HostMemConfig, host_mem_reserve_bytes
from orchestrator.scheduler.admission import AdmissionController, RunningAllocation
from orchestrator.types import DeviceInfo, ResourceDemand

GIB = 1024**3


def _controller() -> tuple[AdmissionController, RunningAllocation]:
    device = DeviceInfo(
        device_id="d0",
        index=0,
        name="test-gpu",
        total_vram_bytes=24 * GIB,
        used_vram_bytes=12 * GIB,
    )
    controller = AdmissionController(
        devices=[device],
        host_total_bytes=64 * GIB,
        host_available_bytes=32 * GIB,
        host_reserve_bytes=5 * GIB,
    )
    running = RunningAllocation(
        task_id="old",
        device_id="d0",
        demand=ResourceDemand(vram_bytes=10 * GIB, host_mem_bytes=4 * GIB),
    )
    return controller, running


def test_free_now_uses_actual_and_estimate() -> None:
    controller, running = _controller()
    # used=12, estimate=10 -> max=12, free=12
    assert controller.free_now("d0", [running]) == 12 * GIB
    assert controller.external_vram("d0", [running]) == 2 * GIB


def test_head_reservation_invariant() -> None:
    controller, running = _controller()
    head = ResourceDemand(vram_bytes=16 * GIB, host_mem_bytes=2 * GIB)
    # Current running tasks will finish; external 2 GiB remains -> 22 GiB future.
    assert controller.head_can_fit_eventually(head, [running], {"d0": 0}, 0)
    assert controller.head_can_fit_eventually(head, [running], {"d0": 5 * GIB}, 0)
    assert not controller.head_can_fit_eventually(head, [running], {"d0": 8 * GIB}, 0)


def test_host_reserve_is_a_floor() -> None:
    controller, _ = _controller()
    # 32 - 28 = 4 < reserve(5) -> cannot place
    assert not controller.can_place_now(
        ResourceDemand(vram_bytes=0, host_mem_bytes=28 * GIB), "d0", []
    )
    assert controller.can_place_now(
        ResourceDemand(vram_bytes=0, host_mem_bytes=27 * GIB), "d0", []
    )


def test_never_fits() -> None:
    controller, _ = _controller()
    assert controller.never_fits(ResourceDemand(vram_bytes=25 * GIB))
    assert not controller.never_fits(ResourceDemand(vram_bytes=24 * GIB))
    assert controller.never_fits(ResourceDemand(host_mem_bytes=60 * GIB))
    assert not controller.never_fits(ResourceDemand(host_mem_bytes=59 * GIB))


def test_host_mem_reserve_formula() -> None:
    cfg = HostMemConfig(reserve_gib=5.0, reserve_ratio=0.05)
    assert host_mem_reserve_bytes(32 * GIB, cfg) == 5 * GIB
    assert host_mem_reserve_bytes(64 * GIB, cfg) == 5 * GIB
    assert host_mem_reserve_bytes(128 * GIB, cfg) == int(6.4 * GIB)
    assert host_mem_reserve_bytes(512 * GIB, cfg) == int(25.6 * GIB)
