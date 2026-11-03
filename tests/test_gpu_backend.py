from __future__ import annotations

from orchestrator.monitor.gpu import GpuBackend


def test_unavailable_device_memory_is_unknown_not_zero() -> None:
    gpu = GpuBackend(enable=False)
    assert gpu.device_memory("0") is None
    assert gpu.device_used_vram("0") is None
