from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from orchestrator.monitor.task_monitor import TaskMonitor
from orchestrator.types import DeviceInfo


class FakeGpu:
    def __init__(self, *, current_used: int, process_memory: dict[int, int]) -> None:
        self.current_used = current_used
        self.processes = process_memory

    def device_used_vram(self, device_id: str) -> int:
        return self.current_used

    def process_memory(self, device_id: str) -> dict[int, int]:
        return dict(self.processes)


def _monitor(
    tmp_path: Path,
    gpu: FakeGpu,
    *,
    baseline_vram_bytes: int = 100,
) -> TaskMonitor:
    return TaskMonitor(
        root_pid=os.getpid(),
        workdir=tmp_path,
        task_id="t1",
        device=DeviceInfo(
            device_id="GPU-test",
            index=0,
            name="test-gpu",
            total_vram_bytes=16 * 1024**3,
            kind="cuda",
        ),
        gpu=gpu,  # type: ignore[arg-type]
        interval_s=0.1,
        baseline_vram_bytes=baseline_vram_bytes,
    )


def test_task_monitor_uses_device_delta_with_single_gpu_process(tmp_path: Path) -> None:
    gpu = FakeGpu(current_used=150, process_memory={123: 50})
    sample = _monitor(tmp_path, gpu).sample()
    assert sample["vram_bytes"] == 50
    assert sample["vram_source"] == "nvml_delta"
    assert sample["gpu_process_count"] == 1


def test_task_monitor_marks_multiple_gpu_processes_unknown(tmp_path: Path) -> None:
    gpu = FakeGpu(current_used=150, process_memory={123: 50, 456: 20})
    sample = _monitor(tmp_path, gpu).sample()
    assert sample["vram_bytes"] is None
    assert sample["vram_source"] == "unknown"
    assert sample["gpu_process_count"] == 2


def test_vram_summary_does_not_coerce_unknown_to_zero(tmp_path: Path) -> None:
    gpu = FakeGpu(current_used=150, process_memory={123: 50})
    monitor = _monitor(tmp_path, gpu)
    monitor._samples = [  # type: ignore[attr-defined]
        {
            "ts": 1.0,
            "host_rss_bytes": 100,
            "host_cpu_percent": 1.0,
            "vram_bytes": None,
            "vram_source": "unknown",
            "num_processes": 1,
        }
    ]
    stats: dict[str, Any] = monitor._build_summary()["vram_bytes"]  # type: ignore[attr-defined]
    assert stats["peak"] is None
    assert stats["known_samples"] == 0
    assert stats["unknown_samples"] == 1
    assert stats["source"] == "unknown"
