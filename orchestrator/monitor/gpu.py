from __future__ import annotations

import logging
import threading
from typing import Any

from ..types import DeviceInfo

logger = logging.getLogger(__name__)


class GpuBackend:
    """Small NVML wrapper.

    pynvml is optional. If it is missing or NVML cannot be initialised, the
    backend reports no devices and the orchestrator falls back to a CPU
    pseudo-device / configured devices.
    """

    def __init__(self, enable: bool = True) -> None:
        self.available = False
        self._nvml = None
        self._lock = threading.RLock()
        self._handles: list[Any] = []
        self._uuids: list[str] = []
        if not enable:
            return
        try:
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FutureWarning)
                import pynvml  # type: ignore

            pynvml.nvmlInit()
            self._nvml = pynvml
            self._refresh_handles()
            self.available = True
        except Exception as exc:  # ImportError, NVML error, no driver...
            logger.info("NVML unavailable (%s); GPU metrics disabled", exc)
            self._nvml = None
            self.available = False

    # ------------------------------------------------------------------
    def _refresh_handles(self) -> None:
        nvml = self._nvml
        if nvml is None:
            return
        handles = []
        uuids = []
        try:
            count = nvml.nvmlDeviceGetCount()
        except Exception:
            count = 0
        for idx in range(count):
            try:
                handle = nvml.nvmlDeviceGetHandleByIndex(idx)
                raw_uuid = nvml.nvmlDeviceGetUUID(handle)
                uuid = raw_uuid.decode("utf-8") if isinstance(raw_uuid, bytes) else str(raw_uuid)
                handles.append(handle)
                uuids.append(uuid)
            except Exception as exc:
                logger.debug("Could not inspect GPU %s: %s", idx, exc)
        self._handles = handles
        self._uuids = uuids

    def _handle_for(self, device_id: str) -> tuple[int, Any] | None:
        if device_id in self._uuids:
            idx = self._uuids.index(device_id)
            return idx, self._handles[idx]
        # Accept an index string as a fallback (configured devices).
        try:
            idx = int(device_id)
        except (TypeError, ValueError):
            return None
        if 0 <= idx < len(self._handles):
            return idx, self._handles[idx]
        return None

    # ------------------------------------------------------------------
    def _device_info(self, idx: int) -> DeviceInfo:
        nvml = self._nvml
        handle = self._handles[idx]
        try:
            name_raw = nvml.nvmlDeviceGetName(handle)
            name = name_raw.decode("utf-8") if isinstance(name_raw, bytes) else str(name_raw)
        except Exception:
            name = f"GPU {idx}"
        total = used = 0
        util = None
        try:
            mem = nvml.nvmlDeviceGetMemoryInfo(handle)
            total, used = int(mem.total), int(mem.used)
        except Exception:
            pass
        try:
            rates = nvml.nvmlDeviceGetUtilizationRates(handle)
            util = float(rates.gpu)
        except Exception:
            pass
        return DeviceInfo(
            device_id=self._uuids[idx] if idx < len(self._uuids) else str(idx),
            index=idx,
            name=name,
            total_vram_bytes=total,
            used_vram_bytes=used,
            kind="cuda",
            env_var="CUDA_VISIBLE_DEVICES",
            utilization=util,
        )

    def list_devices(self) -> list[DeviceInfo]:
        with self._lock:
            if not self.available or self._nvml is None:
                return []
            return [self._device_info(idx) for idx in range(len(self._handles))]

    def devices_by_indices(self, indices: list[int]) -> list[DeviceInfo]:
        """Resolve selected physical GPU indices through NVML.

        Unlike an index string in ``devices[].device_id``, these DeviceInfo
        objects carry the real UUID, so admission can match live NVML usage
        and ``CUDA_VISIBLE_DEVICES`` gets a stable identifier.
        """
        with self._lock:
            if not self.available or self._nvml is None:
                raise RuntimeError(
                    "device_indices requires NVML/GPU availability; "
                    "set monitor.enable_gpu=true and run on a CUDA host"
                )
            if not indices:
                raise RuntimeError("device_indices must not be empty")
            if len(set(indices)) != len(indices):
                raise RuntimeError("device_indices contains duplicates")
            count = len(self._handles)
            bad = [idx for idx in indices if idx < 0 or idx >= count]
            if bad:
                available = ", ".join(str(i) for i in range(count)) or "none"
                raise RuntimeError(
                    f"device_indices contains unavailable GPU index(es) {bad}; "
                    f"visible NVML indices: {available}"
                )
            return [self._device_info(idx) for idx in indices]

    def device_stats(self) -> list[dict[str, Any]]:
        return [d.to_dict() for d in self.list_devices()]

    def device_memory(self, device_id: str) -> tuple[int, int] | None:
        """Return ``(used_bytes, total_bytes)`` for one device.

        This is a whole-device NVML query and does not depend on process PID
        namespaces, so it works from inside containers. ``None`` means the
        device or NVML is unavailable; callers must not turn that into 0.
        """
        with self._lock:
            if not self.available or self._nvml is None:
                return None
            found = self._handle_for(device_id)
            if found is None:
                return None
            _, handle = found
            try:
                mem = self._nvml.nvmlDeviceGetMemoryInfo(handle)
                return int(mem.used), int(mem.total)
            except Exception:
                return None

    def device_used_vram(self, device_id: str) -> int | None:
        """Whole-device used VRAM in bytes, or None when unavailable."""
        memory = self.device_memory(device_id)
        return memory[0] if memory is not None else None

    def process_memory(self, device_id: str) -> dict[int, int]:
        """Return {pid: used_vram_bytes} for one device, best effort."""
        with self._lock:
            if not self.available or self._nvml is None:
                return {}
            found = self._handle_for(device_id)
            if found is None:
                return {}
            _, handle = found
            nvml = self._nvml
            out: dict[int, int] = {}
            for getter_name in (
                "nvmlDeviceGetComputeRunningProcesses",
                "nvmlDeviceGetGraphicsRunningProcesses",
            ):
                getter = getattr(nvml, getter_name, None)
                if getter is None:
                    continue
                try:
                    procs = getter(handle)
                except Exception:
                    continue
                for proc in procs:
                    try:
                        pid = int(proc.pid)
                        used = proc.usedGpuMemory
                        # NVML returns a sentinel (2**64-1) when unavailable.
                        if used is None or used < 0 or used > 1 << 60:
                            continue
                        out[pid] = int(used)
                    except Exception:
                        continue
            return out

    def shutdown(self) -> None:
        with self._lock:
            if self.available and self._nvml is not None:
                try:
                    self._nvml.nvmlShutdown()
                except Exception:
                    pass
            self.available = False
            self._nvml = None
            self._handles = []
            self._uuids = []
