from __future__ import annotations

from types import SimpleNamespace

import pytest

from orchestrator.monitor.gpu import GpuBackend


class _FakeNvml:
    def nvmlDeviceGetName(self, handle: int) -> bytes:
        return f"Fake GPU {handle}".encode("utf-8")

    def nvmlDeviceGetMemoryInfo(self, handle: int) -> SimpleNamespace:
        return SimpleNamespace(total=(handle + 1) * 1024**3, used=handle * 1024**2)

    def nvmlDeviceGetUtilizationRates(self, handle: int) -> SimpleNamespace:
        return SimpleNamespace(gpu=float(handle * 10))


def _fake_gpu(count: int = 6) -> GpuBackend:
    gpu = GpuBackend(enable=False)
    gpu.available = True
    gpu._nvml = _FakeNvml()
    gpu._handles = list(range(count))
    gpu._uuids = [f"GPU-{idx}" for idx in range(count)]
    return gpu


def test_unavailable_device_memory_is_unknown_not_zero() -> None:
    gpu = GpuBackend(enable=False)
    assert gpu.device_memory("0") is None
    assert gpu.device_used_vram("0") is None


def test_list_devices_still_lists_all_devices() -> None:
    gpu = _fake_gpu(3)
    devices = gpu.list_devices()
    assert [device.index for device in devices] == [0, 1, 2]
    assert [device.device_id for device in devices] == ["GPU-0", "GPU-1", "GPU-2"]


def test_devices_by_indices_returns_real_uuids_in_requested_order() -> None:
    gpu = _fake_gpu(6)
    devices = gpu.devices_by_indices([0, 2, 5])
    assert [device.index for device in devices] == [0, 2, 5]
    assert [device.device_id for device in devices] == ["GPU-0", "GPU-2", "GPU-5"]
    assert [device.total_vram_bytes for device in devices] == [
        1 * 1024**3,
        3 * 1024**3,
        6 * 1024**3,
    ]
    assert all(device.kind == "cuda" for device in devices)
    assert all(device.env_var == "CUDA_VISIBLE_DEVICES" for device in devices)


def test_devices_by_indices_rejects_bad_inputs() -> None:
    gpu = _fake_gpu(6)
    with pytest.raises(RuntimeError, match="visible NVML indices"):
        gpu.devices_by_indices([0, 9])
    with pytest.raises(RuntimeError, match="duplicates"):
        gpu.devices_by_indices([0, 0])
    with pytest.raises(RuntimeError, match="must not be empty"):
        gpu.devices_by_indices([])


def test_devices_by_indices_requires_nvml() -> None:
    gpu = GpuBackend(enable=False)
    with pytest.raises(RuntimeError, match="requires NVML"):
        gpu.devices_by_indices([0])
