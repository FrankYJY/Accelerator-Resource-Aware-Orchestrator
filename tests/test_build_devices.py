from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.config import OrchestratorConfig
from orchestrator.run import build_devices
from orchestrator.types import DeviceInfo


class _StubGpu:
    def __init__(self, available: bool = True) -> None:
        self.available = available
        self.requested: list[int] | None = None

    def devices_by_indices(self, indices: list[int]) -> list[DeviceInfo]:
        self.requested = list(indices)
        return [
            DeviceInfo(
                device_id=f"GPU-{idx}",
                index=idx,
                name=f"GPU {idx}",
                total_vram_bytes=1024**3,
                kind="cuda",
            )
            for idx in indices
        ]

    def list_devices(self) -> list[DeviceInfo]:
        return []


def test_build_devices_uses_device_indices(tmp_path: Path) -> None:
    gpu = _StubGpu()
    config = OrchestratorConfig(
        experiment_root=tmp_path,
        device_indices=[0, 2, 5],
    )
    devices = build_devices(config, gpu)
    assert gpu.requested == [0, 2, 5]
    assert [device.device_id for device in devices] == ["GPU-0", "GPU-2", "GPU-5"]


def test_build_devices_fails_if_nvml_unavailable(tmp_path: Path) -> None:
    gpu = _StubGpu(available=False)

    def _raise(indices: list[int]) -> list[DeviceInfo]:
        raise RuntimeError("device_indices requires NVML/GPU availability")

    gpu.devices_by_indices = _raise  # type: ignore[method-assign]
    config = OrchestratorConfig(
        experiment_root=tmp_path,
        device_indices=[0],
    )
    with pytest.raises(SystemExit, match="device_indices"):
        build_devices(config, gpu)


def test_build_devices_without_selection_still_auto_detects(tmp_path: Path) -> None:
    gpu = _StubGpu()
    config = OrchestratorConfig(experiment_root=tmp_path)
    devices = build_devices(config, gpu)
    assert [device.device_id for device in devices] == ["cpu"]
