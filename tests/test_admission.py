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


def _multi_device_controller(policy: str) -> AdmissionController:
    devices = [
        DeviceInfo("d0", 0, "g0", 24 * GIB, 20 * GIB, utilization=90.0),
        DeviceInfo("d1", 1, "g1", 24 * GIB, 4 * GIB, utilization=10.0),
        DeviceInfo("d2", 2, "g2", 24 * GIB, 12 * GIB, utilization=50.0),
    ]
    return AdmissionController(
        devices=devices,
        host_total_bytes=64 * GIB,
        host_available_bytes=32 * GIB,
        host_reserve_bytes=5 * GIB,
        placement_policy=policy,
    )


def test_placement_policies() -> None:
    demand = ResourceDemand(vram_bytes=2 * GIB)
    assert _multi_device_controller("least_loaded").choose_device(demand, []) == "d1"
    assert _multi_device_controller("best_fit").choose_device(demand, []) == "d0"
    assert _multi_device_controller("first_fit").choose_device(demand, []) == "d0"
    assert _multi_device_controller("by_utilization").choose_device(demand, []) == "d1"

    round_robin = _multi_device_controller("round_robin")
    assert [round_robin.choose_device(demand, []) for _ in range(4)] == [
        "d0",
        "d1",
        "d2",
        "d0",
    ]


def test_least_loaded_accounts_for_running_allocations() -> None:
    devices = [
        DeviceInfo("d0", 0, "g0", 24 * GIB, 0),
        DeviceInfo("d1", 1, "g1", 24 * GIB, 0),
    ]
    controller = AdmissionController(
        devices=devices,
        host_total_bytes=64 * GIB,
        host_available_bytes=32 * GIB,
        host_reserve_bytes=5 * GIB,
        placement_policy="least_loaded",
    )
    running = [
        RunningAllocation(
            task_id="running",
            device_id="d0",
            demand=ResourceDemand(vram_bytes=10 * GIB),
        )
    ]
    assert controller.choose_device(ResourceDemand(vram_bytes=1 * GIB), running) == "d1"


def test_placement_tie_breaks_by_device_index() -> None:
    devices = [
        DeviceInfo("d1", 1, "g1", 24 * GIB, 4 * GIB),
        DeviceInfo("d0", 0, "g0", 24 * GIB, 4 * GIB),
    ]
    controller = AdmissionController(
        devices=devices,
        host_total_bytes=64 * GIB,
        host_available_bytes=32 * GIB,
        host_reserve_bytes=5 * GIB,
        placement_policy="least_loaded",
    )
    assert controller.choose_device(ResourceDemand(vram_bytes=1 * GIB), []) == "d0"


def test_by_utilization_falls_back_to_least_loaded() -> None:
    devices = [
        DeviceInfo("d0", 0, "g0", 24 * GIB, 20 * GIB),
        DeviceInfo("d1", 1, "g1", 24 * GIB, 4 * GIB),
    ]
    controller = AdmissionController(
        devices=devices,
        host_total_bytes=64 * GIB,
        host_available_bytes=32 * GIB,
        host_reserve_bytes=5 * GIB,
        placement_policy="by_utilization",
    )
    # Both utilization values are None; least_loaded chooses d1 (more free).
    assert controller.choose_device(ResourceDemand(vram_bytes=1 * GIB), []) == "d1"
