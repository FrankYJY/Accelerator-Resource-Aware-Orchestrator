from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import OrchestratorConfig, host_mem_reserve_bytes
from ..monitor.files import JsonlWriter
from ..monitor.gpu import GpuBackend
from ..monitor.pid_probe import VramAttributionState
from ..monitor.system_monitor import SystemMonitor
from ..predictor.history import HistoryPredictor
from ..runner.runner import Runner
from ..sources.base import TaskSource
from ..types import (
    AdmissionDecision,
    DeviceInfo,
    ResourceDemand,
    ResourceEstimate,
    RunCounts,
    TaskResult,
    TaskSpec,
    TaskStatus,
)
from ..utils import MIB, atomic_write_json, now
from .admission import AdmissionController, RunningAllocation
from .reservation import ResourceLedger

logger = logging.getLogger(__name__)


@dataclass
class PendingTask:
    spec: TaskSpec
    estimate: ResourceEstimate
    enqueued_at: float = field(default_factory=now)


@dataclass
class RunningTask:
    spec: TaskSpec
    estimate: ResourceEstimate
    runner: Runner
    device_id: str
    started_at: float
    is_post_head: bool = False


class Dispatcher:
    """Single-process scheduler and lifecycle manager."""

    def __init__(
        self,
        *,
        config: OrchestratorConfig,
        source: TaskSource,
        predictor: HistoryPredictor,
        devices: list[DeviceInfo],
        gpu: GpuBackend | None = None,
        vram_attribution: VramAttributionState | None = None,
    ) -> None:
        self.config = config
        self.source = source
        self.predictor = predictor
        self.vram_attribution = vram_attribution or VramAttributionState()
        self.max_outstanding = (
            int(config.max_outstanding)
            if config.max_outstanding is not None
            else int(config.max_pending)
        )
        self.devices = list(devices)
        if not self.devices:
            self.devices = [DeviceInfo(device_id="cpu", index=0, name="cpu", kind="cpu", env_var="")]
        self.device_by_id = {d.device_id: d for d in self.devices}
        self.gpu = gpu

        import psutil

        vm = psutil.virtual_memory()
        self.host_total_bytes = int(vm.total)
        self.host_available_bytes = int(vm.available)
        self.host_reserve_bytes = host_mem_reserve_bytes(vm.total, config.host_mem)
        self.admission = AdmissionController(
            devices=self.devices,
            host_total_bytes=self.host_total_bytes,
            host_available_bytes=self.host_available_bytes,
            host_reserve_bytes=self.host_reserve_bytes,
            placement_policy=config.scheduler.placement_policy,
        )
        self.ledger = ResourceLedger()
        self.host_capacity_bytes = max(0, self.host_total_bytes - self.host_reserve_bytes)
        self.vram_reserve_bytes = max(0, int(config.scheduler.vram_reserve_mib) * MIB)

        self.queue: list[PendingTask] = []
        self.running: dict[str, RunningTask] = {}
        self.counts = RunCounts()
        self.result_queue: "queue.Queue[TaskResult]" = queue.Queue()
        self.stop_event = threading.Event()
        self.stop_asking = False

        self.source_finite = bool(getattr(source, "finite", False))
        self.source_total_trials = getattr(source, "total_trials", None)
        self.source_ramp_one_per_device = bool(
            getattr(source, "ramp_one_per_device", False)
        )
        # Cold start takes precedence over the source's one-per-device ramp.
        # This lets grid mode use K serial warmup rounds when explicitly
        # enabled, while keeping ramp as the default when cold_start is off.
        self.cold_start_active = bool(
            config.cold_start.enabled and config.cold_start.per_device > 0
        )
        self.ramp_one_per_device = self.source_ramp_one_per_device and not self.cold_start_active
        self._ramp_started: set[str] = set()
        self._ramp_done = not self.ramp_one_per_device
        self.cold_start_remaining = (
            int(config.cold_start.per_device) * len(self.devices) if self.cold_start_active else 0
        )
        # Grid sources still skip cells that cannot fit even on an empty
        # system during cold start; other sources keep the original
        # "all generated trials run" cold-start behavior.
        self.enforce_never_fits_in_cold_start = bool(
            getattr(source, "enforce_never_fits", False)
        )
        self.post_head_vram: dict[str, int] = {d.device_id: 0 for d in self.devices}
        self.post_head_host = 0

        if config.target_trials is not None:
            self.target_mode = "cumulative"
            baseline_fn = getattr(source, "cumulative_baseline", None)
            self.cumulative_baseline = int(baseline_fn(config.count_mode)) if baseline_fn else 0
        elif config.increment_trials is not None:
            self.target_mode = "increment"
            self.cumulative_baseline = 0
        elif self.source_finite:
            self.target_mode = "source"
            self.cumulative_baseline = 0
        else:
            self.target_mode = "unbounded"
            self.cumulative_baseline = 0

        self.mode = "cold_start" if self.cold_start_active else "running"
        self.finished = False
        self.started_at = now()
        self._last_state_write = 0.0
        self._last_start_ts = 0.0
        self._last_watchdog_check = 0.0
        self._below_hard = 0
        self._last_kill = 0.0
        self._index_writer: JsonlWriter | None = None
        self._decision_writer: JsonlWriter | None = None
        self._system_monitor: SystemMonitor | None = None
        self._stop_file = self.config.orchestrator_root / "stop"
        self._drain_file = self.config.orchestrator_root / "drain"
        self._pause_file = self.config.orchestrator_root / "pause"
        self.paused = False

    # ------------------------------------------------------------------
    def request_stop(self) -> None:
        self.stop_event.set()

    def run(self) -> None:
        self.config.prepare_dirs()
        for stale in (self._stop_file, self._drain_file):
            try:
                stale.unlink()
            except OSError:
                pass
        self._index_writer = JsonlWriter(self.config.monitor_root / "index.jsonl", flush_every=1)
        self._decision_writer = JsonlWriter(
            self.config.orchestrator_root / "decisions.jsonl", flush_every=1
        )
        self._system_monitor = SystemMonitor(
            monitor_dir=self.config.monitor_root,
            gpu=self.gpu,
            configured_devices=self.devices,
            interval_s=self.config.monitor.interval_s,
            flush_every_samples=self.config.monitor.flush_every_samples,
        )
        self._system_monitor.start()
        # Reflect a pre-existing pause file in the first state write.
        self._pause_requested()
        if self.target_mode == "unbounded":
            logger.warning(
                "No target_trials/increment_trials set; running unbounded. "
                "Press Ctrl+C once to stop gracefully, or create %s",
                self._stop_file,
            )
        self._write_state()
        logger.info(
            "Dispatcher started: root=%s devices=%s cold_start=%s reserve=%s",
            self.config.experiment_root,
            [(d.device_id, d.kind) for d in self.devices],
            self.cold_start_remaining,
            self.host_reserve_bytes,
        )
        try:
            while True:
                self._drain_results()
                self._maybe_ask()
                self._update_system()
                self._schedule()
                self._check_watchdog()
                self._write_state_if_due()
                if self._stop_file.exists():
                    self.stop_event.set()
                if self.stop_event.is_set():
                    break
                if self._is_done():
                    break
                time.sleep(0.1)
        except KeyboardInterrupt:
            logger.info("KeyboardInterrupt received; stopping")
            self.stop_event.set()
        finally:
            self._shutdown()

    # ------------------------------------------------------------------
    def _target_reached(self) -> bool:
        if self.target_mode in {"unbounded", "source"}:
            return False
        if self.target_mode == "cumulative":
            target = int(self.config.target_trials or 0)
            if self.config.count_mode == "asked":
                return self.cumulative_baseline + self.counts.asked >= target
            return self.cumulative_baseline + self.counts.completed + self.counts.running >= target
        increment = int(self.config.increment_trials or 0)
        if self.config.count_mode == "asked":
            return self.counts.asked >= increment
        return self.counts.completed + self.counts.running >= increment

    def _is_done(self) -> bool:
        if self.stop_event.is_set():
            return True
        return self.stop_asking and not self.queue and not self.running

    def _drain_requested(self) -> bool:
        if not self._drain_file.exists():
            return False
        if not self.stop_asking:
            logger.info(
                "Drain file detected; stopping new task generation, "
                "waiting for queued/running tasks: %s",
                self._drain_file,
            )
        self.stop_asking = True
        return True

    def _pause_requested(self) -> bool:
        """True while generation/starting is paused.

        Drain wins over pause: drain means "finish queued/running work", so
        an existing drain file lets the queue start even if pause also exists.
        """
        requested = self._pause_file.exists() and not self._drain_file.exists()
        if requested != self.paused:
            self.paused = requested
            if requested:
                logger.info(
                    "Pause file detected; not asking for new trials or "
                    "starting queued tasks: %s",
                    self._pause_file,
                )
            else:
                logger.info("Pause cleared; resuming generation and scheduling")
        return requested

    def _outstanding_count(self) -> int:
        return len(self.queue) + len(self.running)

    def _maybe_ask(self) -> None:
        if self.stop_asking:
            return
        if self._drain_requested():
            return
        if self._pause_requested():
            return
        if self._outstanding_count() >= self.max_outstanding:
            return
        if self._target_reached():
            self.stop_asking = True
            return
        if self.config.max_asked is not None and self.counts.asked >= int(self.config.max_asked):
            self.stop_asking = True
            return
        while (
            len(self.queue) < int(self.config.max_pending)
            and self._outstanding_count() < self.max_outstanding
        ):
            if self._drain_requested():
                break
            if self._pause_requested():
                break
            try:
                spec = self.source.ask()
            except Exception:
                logger.exception("TaskSource.ask() failed; stopping generation")
                self.stop_asking = True
                break
            if spec is None:
                self.stop_asking = True
                break
            self.counts.asked += 1
            estimate = self.predictor.estimate(spec)
            # During Optuna cold start every generated trial must run
            # (host-memory protection is the only exception, enforced by
            # Runner/admission at launch time). Grid sources opt out: a cell
            # that cannot fit even on an empty system is PRUNED and covered
            # instead of forcing a doomed launch.
            skip_never_fits = (
                not self.cold_start_active or self.enforce_never_fits_in_cold_start
            )
            if skip_never_fits and self.admission.never_fits(estimate.demand):
                result = self._make_result(
                    spec,
                    TaskStatus.SKIPPED_NEVER_FITS,
                    error_type="never_fits",
                    error_message="predicted demand exceeds empty-system capacity",
                )
                self.counts.skipped += 1
                self._set_source_state(spec.task_id, "skipped")
                self._tell_source(result)
                self._write_index(result, None, estimate)
                self._decision(
                    AdmissionDecision(
                        task_id=spec.task_id,
                        state="skipped_never_fits",
                        reason="predicted demand exceeds empty-system capacity",
                        estimate=estimate,
                    )
                )
            else:
                self.queue.append(PendingTask(spec=spec, estimate=estimate))
                self.counts.queued = len(self.queue)
                self._set_source_state(spec.task_id, "queued")
                self._decision(
                    AdmissionDecision(
                        task_id=spec.task_id,
                        state="queued",
                        reason=estimate.demand.source,
                        estimate=estimate,
                    )
                )
            if self._target_reached():
                self.stop_asking = True
                break
            if self.config.max_asked is not None and self.counts.asked >= int(self.config.max_asked):
                self.stop_asking = True
                break
        self.counts.queued = len(self.queue)

    # ------------------------------------------------------------------
    def _update_system(self) -> None:
        snapshot = self._system_monitor.latest() if self._system_monitor else None
        if snapshot:
            self.admission.update_system(snapshot)
        else:
            try:
                import psutil

                vm = psutil.virtual_memory()
                self.admission.update_host_only(vm.total, vm.available)
            except Exception:
                pass

    def _allocations(self) -> list[RunningAllocation]:
        return [
            RunningAllocation(
                task_id=rt.spec.task_id,
                device_id=rt.device_id,
                demand=rt.estimate.demand,
            )
            for rt in self.running.values()
        ]

    def _vram_capacity(self, device: DeviceInfo) -> int:
        return max(0, int(device.total_vram_bytes) - self.vram_reserve_bytes)

    def _running_on_device(self, device_id: str) -> int:
        return sum(1 for rt in self.running.values() if rt.device_id == device_id)

    def _global_cap_reached(self) -> bool:
        limit = self.config.scheduler.max_running
        return limit is not None and len(self.running) >= int(limit)

    def _can_start_more(self, device_id: str) -> bool:
        if self._global_cap_reached():
            return False
        limit = self.config.scheduler.max_running_per_device
        return limit is None or self._running_on_device(device_id) < int(limit)

    def _ledger_can_acquire(self, device: DeviceInfo, demand: ResourceDemand) -> bool:
        return self.ledger.can_acquire(
            task_id="__probe__",
            device_id=device.device_id,
            demand=demand,
            host_capacity=self.host_capacity_bytes,
            vram_capacity=self._vram_capacity(device),
        )

    def _reserved_free_vram(self) -> dict[str, int]:
        return {
            device.device_id: max(
                0,
                self._vram_capacity(device)
                - self.ledger.vram_reserved(device.device_id),
            )
            for device in self.devices
        }

    def _can_start_now(self) -> bool:
        """Global start gate: at least min_start_interval_s between starts."""
        interval = float(self.config.min_start_interval_s)
        if interval <= 0:
            return True
        return (time.time() - self._last_start_ts) >= interval

    def _schedule(self) -> None:
        if self._pause_requested():
            return
        if self.cold_start_active:
            self._schedule_cold_start()
        elif self.ramp_one_per_device and not self._ramp_done:
            self._schedule_ramp()
        else:
            self._schedule_normal()

    def _schedule_ramp(self) -> None:
        """Start at most one task per device, then hand over to normal packing."""
        if not self.queue or self.ledger.is_overcommitted() or self._global_cap_reached():
            return
        allocations = self._allocations()
        for device in self.devices:
            if device.device_id in self._ramp_started:
                continue
            if not self.queue or self._global_cap_reached():
                break
            if not self._can_start_more(device.device_id):
                continue
            if not self._can_start_now():
                break
            if self.admission.host_available_bytes < self.host_reserve_bytes:
                break
            chosen: int | None = None
            for idx, pending in enumerate(self.queue):
                if self.admission.never_fits(pending.estimate.demand):
                    continue
                if not self._ledger_can_acquire(device, pending.estimate.demand):
                    continue
                if self.admission.can_place_now(
                    pending.estimate.demand, device.device_id, allocations
                ):
                    chosen = idx
                    break
            self._ramp_started.add(device.device_id)
            if chosen is None:
                continue
            pending = self.queue.pop(chosen)
            self.counts.queued = len(self.queue)
            if not self._start_task(pending, device, is_post_head=False):
                self.queue.insert(chosen, pending)
                self.counts.queued = len(self.queue)
                if self.paused:
                    # Do not consume this device's ramp slot while paused.
                    self._ramp_started.discard(device.device_id)
                continue
            allocations = self._allocations()
        if len(self._ramp_started) >= len(self.devices):
            self._ramp_done = True

    def _schedule_cold_start(self) -> None:
        # Also leave cold start when the source is exhausted: a finite grid
        # may have fewer cells than cold_start.per_device × devices.
        if self.cold_start_remaining <= 0 or (self.stop_asking and not self.queue):
            if not self.running:
                self.cold_start_active = False
                self.mode = "running"
                self._reset_post_head()
                logger.info("Cold start finished; entering prediction mode")
            return
        if not self.queue or self._global_cap_reached():
            return
        busy = {rt.device_id for rt in self.running.values()}
        for device in self.devices:
            if self.cold_start_remaining <= 0 or not self.queue:
                break
            if self._global_cap_reached():
                break
            if not self._can_start_now():
                break
            if not self._can_start_more(device.device_id):
                continue
            if device.device_id in busy:
                continue
            if self.admission.host_available_bytes < self.host_reserve_bytes:
                break
            pending = self.queue.pop(0)
            self.counts.queued = len(self.queue)
            if not self._start_task(
                pending,
                device,
                is_post_head=False,
                force_reservation=True,
            ):
                self.queue.insert(0, pending)
                self.counts.queued = len(self.queue)
                break
            self.cold_start_remaining -= 1
            busy.add(device.device_id)

    def _schedule_normal(self) -> None:
        if not self.queue or self.ledger.is_overcommitted():
            return

        # 1) Admit the FIFO head as long as it fits now.
        while self.queue:
            if self._global_cap_reached() or not self._can_start_now():
                return
            head = self.queue[0]
            if self.admission.never_fits(head.estimate.demand):
                self.queue.pop(0)
                self.counts.queued = len(self.queue)
                self._skip_pending(head, "never_fits")
                self._reset_post_head()
                continue
            device_id = self.admission.choose_device(
                head.estimate.demand,
                self._allocations(),
                eligible=lambda device: (
                    self._can_start_more(device.device_id)
                    and self._ledger_can_acquire(device, head.estimate.demand)
                ),
                reserved_free=self._reserved_free_vram(),
            )
            if device_id is None:
                break
            self.queue.pop(0)
            self.counts.queued = len(self.queue)
            if not self._start_task(
                head, self.device_by_id[device_id], is_post_head=False
            ):
                self.queue.insert(0, head)
                self.counts.queued = len(self.queue)
                break
            self._reset_post_head()

        if not self.queue:
            return

        # 2) Conservative backfill while the head waits. Only admit a later
        #    task if the head can still eventually fit somewhere.
        if self._global_cap_reached() or not self._can_start_now():
            return
        head = self.queue[0]
        allocations = self._allocations()
        i = 1
        while i < len(self.queue):
            if self._global_cap_reached() or not self._can_start_now():
                break
            pending = self.queue[i]
            if self.admission.never_fits(pending.estimate.demand):
                self.queue.pop(i)
                self.counts.queued = len(self.queue)
                self._skip_pending(pending, "never_fits")
                continue
            device_id = self.admission.choose_device(
                pending.estimate.demand,
                allocations,
                host_extra=self.post_head_host,
                eligible=lambda device: (
                    self._can_start_more(device.device_id)
                    and self._ledger_can_acquire(device, pending.estimate.demand)
                ),
                reserved_free=self._reserved_free_vram(),
            )
            if device_id is None:
                i += 1
                continue
            new_vram = dict(self.post_head_vram)
            new_vram[device_id] = new_vram.get(device_id, 0) + int(pending.estimate.demand.vram_bytes)
            new_host = self.post_head_host + int(pending.estimate.demand.host_mem_bytes)
            if not self.admission.head_can_fit_eventually(
                head.estimate.demand, allocations, new_vram, new_host
            ):
                i += 1
                continue
            self.queue.pop(i)
            self.counts.queued = len(self.queue)
            if not self._start_task(
                pending, self.device_by_id[device_id], is_post_head=True
            ):
                self.queue.insert(i, pending)
                self.counts.queued = len(self.queue)
                break
            self.post_head_vram = new_vram
            self.post_head_host = new_host
            allocations = self._allocations()

    def _reset_post_head(self) -> None:
        for device_id in self.post_head_vram:
            self.post_head_vram[device_id] = 0
        self.post_head_host = 0
        for rt in self.running.values():
            rt.is_post_head = False

    # ------------------------------------------------------------------
    def _start_task(
        self,
        pending: PendingTask,
        device: DeviceInfo,
        *,
        is_post_head: bool,
        force_reservation: bool = False,
    ) -> bool:
        if self._pause_requested():
            return False
        if not self._can_start_more(device.device_id):
            return False
        spec = pending.spec
        acquired, overcommitted = self.ledger.try_acquire(
            task_id=spec.task_id,
            device_id=device.device_id,
            demand=pending.estimate.demand,
            host_capacity=self.host_capacity_bytes,
            vram_capacity=self._vram_capacity(device),
            force=force_reservation,
        )
        if not acquired:
            return False
        if overcommitted:
            logger.warning(
                "Forced reservation overcommits %s for task %s",
                device.device_id,
                spec.task_id,
            )
        self._last_start_ts = time.time()
        spec.device_id = device.device_id
        try:
            runner = Runner(
                spec=spec,
                device=device,
                runner_config=self.config.runner,
                monitor_config=self.config.monitor,
                result_queue=self.result_queue,
                gpu=self.gpu,
                config_hash=self.predictor.config_hash(spec.config),
                base_dir=self.config.base_dir or self.config.experiment_root,
                vram_attribution=self.vram_attribution,
                reservation_ledger=self.ledger,
            )
            rt = RunningTask(
                spec=spec,
                estimate=pending.estimate,
                runner=runner,
                device_id=device.device_id,
                started_at=now(),
                is_post_head=is_post_head,
            )
            self.running[spec.task_id] = rt
            self.counts.running = len(self.running)
            self._set_source_state(spec.task_id, "running")
            self._decision(
                AdmissionDecision(
                    task_id=spec.task_id,
                    state="admit_now",
                    reason=f"placed on {device.device_id}",
                    device_id=device.device_id,
                    estimate=pending.estimate,
                )
            )
            runner.start()
        except Exception:
            self.ledger.release(spec.task_id)
            raise
        return True

    def _skip_pending(self, pending: PendingTask, reason: str) -> None:
        result = self._make_result(
            pending.spec,
            TaskStatus.SKIPPED_NEVER_FITS,
            error_type="never_fits",
            error_message=reason,
        )
        self.counts.skipped += 1
        self._set_source_state(pending.spec.task_id, "skipped")
        self._tell_source(result)
        self._write_index(result, None, pending.estimate)
        self._decision(
            AdmissionDecision(
                task_id=pending.spec.task_id,
                state="skipped_never_fits",
                reason=reason,
                estimate=pending.estimate,
            )
        )

    # ------------------------------------------------------------------
    def _drain_results(self) -> None:
        while True:
            try:
                result = self.result_queue.get_nowait()
            except queue.Empty:
                break
            self._finalize_result(result)

    def _finalize_result(self, result: TaskResult) -> None:
        self.ledger.release(result.task_id)
        rt = self.running.pop(result.task_id, None)
        self.counts.running = len(self.running)
        if result.status == TaskStatus.SUCCEEDED:
            self.counts.completed += 1
        elif result.status == TaskStatus.CANCELLED:
            self.counts.cancelled += 1
        else:
            self.counts.failed += 1

        if rt is not None:
            self.predictor.record(result, rt.spec, rt.estimate)
            if rt.is_post_head:
                self.post_head_vram[rt.device_id] = max(
                    0,
                    self.post_head_vram.get(rt.device_id, 0) - int(rt.estimate.demand.vram_bytes),
                )
                self.post_head_host = max(
                    0, self.post_head_host - int(rt.estimate.demand.host_mem_bytes)
                )
        self._set_source_state(result.task_id, result.status.value)
        self._tell_source(result)
        self._write_index(result, rt, rt.estimate if rt else None)

    # ------------------------------------------------------------------
    def _check_watchdog(self) -> None:
        interval = max(1.0, float(self.config.monitor.interval_s))
        t = time.time()
        if t - self._last_watchdog_check < interval:
            return
        self._last_watchdog_check = t
        snapshot = self._system_monitor.latest() if self._system_monitor else None
        if snapshot:
            available = int(snapshot.get("host_available_bytes", 0))
        else:
            try:
                import psutil

                available = int(psutil.virtual_memory().available)
            except Exception:
                return
        hard = int(self.host_reserve_bytes * float(self.config.host_mem.hard_ratio))
        if available < hard:
            self._below_hard += 1
        else:
            self._below_hard = 0
        if (
            self._below_hard >= int(self.config.host_mem.samples_below_hard)
            and self.running
            and t - self._last_kill > max(5.0, interval * 3)
        ):
            victim = max(
                self.running.values(),
                key=lambda rt: (int(rt.estimate.demand.host_mem_bytes), rt.started_at),
            )
            logger.error(
                "Host memory watchdog: available=%s < hard=%s; terminating %s",
                available,
                hard,
                victim.spec.task_id,
            )
            victim.runner.terminate("host_oom_guard")
            self._below_hard = 0
            self._last_kill = t

    # ------------------------------------------------------------------
    def _make_result(
        self,
        spec: TaskSpec,
        status: TaskStatus,
        *,
        error_type: str | None = None,
        error_message: str | None = None,
        device_id: str | None = None,
    ) -> TaskResult:
        t = now()
        return TaskResult(
            task_id=spec.task_id,
            status=status,
            error_type=error_type,
            error_message=error_message,
            trial_id=spec.trial_id,
            family=spec.family,
            device_id=device_id or spec.device_id,
            workdir=spec.workdir,
            result_path=spec.result_path,
            started_at=None,
            ended_at=t,
            duration_s=None,
        )

    def _set_source_state(self, task_id: str, state: str) -> None:
        updater = getattr(self.source, "update_state", None)
        if updater is None:
            return
        try:
            updater(task_id, state)
        except Exception:
            logger.debug("source.update_state failed for %s", task_id, exc_info=True)

    def _tell_source(self, result: TaskResult) -> None:
        try:
            self.source.tell(result)
        except Exception:
            logger.exception("source.tell failed for %s", result.task_id)

    def _decision(self, decision: AdmissionDecision) -> None:
        if self._decision_writer is not None:
            self._decision_writer.write(decision.to_dict())

    def _write_index(
        self,
        result: TaskResult,
        rt: RunningTask | None,
        estimate: ResourceEstimate | None,
    ) -> None:
        if self._index_writer is None:
            return
        summary = result.resource_summary or {}
        peaks = {
            key: (summary.get(key) or {}).get("peak") if isinstance(summary.get(key), dict) else None
            for key in ("host_mem_bytes", "host_rss_bytes", "vram_bytes", "host_cpu_percent")
        }
        vram_summary = summary.get("vram_bytes")
        vram_source = (
            vram_summary.get("source") if isinstance(vram_summary, dict) else None
        )
        host_summary = summary.get("host_mem_bytes")
        host_source = (
            host_summary.get("source") if isinstance(host_summary, dict) else None
        )
        row = {
            "ts": now(),
            "task_id": result.task_id,
            "trial_id": result.trial_id,
            "family": result.family,
            "status": result.status.value,
            "objectives": list(result.objectives) if result.objectives is not None else None,
            "error_type": result.error_type,
            "device_id": result.device_id,
            "started_at": result.started_at,
            "ended_at": result.ended_at,
            "duration_s": result.duration_s,
            "config_hash": self.predictor.config_hash(rt.spec.config) if rt else None,
            "workdir": str(result.workdir) if result.workdir else None,
            "summary_path": (
                str(Path(result.workdir) / "resource_monitor" / "summary.json")
                if result.workdir
                else None
            ),
            "peaks": peaks,
            "host_source": host_source,
            "vram_source": vram_source,
            "estimate": estimate.to_dict() if estimate else None,
        }
        self._index_writer.write(row)

    # ------------------------------------------------------------------
    def _state_payload(self) -> dict[str, Any]:
        allocations = self._allocations()
        state = {
            "ts": now(),
            "mode": (
                "done"
                if self.finished
                else (
                    "stopping"
                    if self.stop_event.is_set()
                    else (
                        "paused"
                        if self.paused
                        else ("cold_start" if self.cold_start_active else "running")
                    )
                )
            ),
            "started_at": self.started_at,
            "paused": self.paused,
            "pause_file": str(self._pause_file),
            "counts": self.counts.to_dict(),
            "target_mode": self.target_mode,
            "target_trials": self.config.target_trials,
            "increment_trials": self.config.increment_trials,
            "source_total_trials": self.source_total_trials,
            "cumulative_baseline": self.cumulative_baseline,
            "count_mode": self.config.count_mode,
            "max_asked": self.config.max_asked,
            "max_pending": self.config.max_pending,
            "max_outstanding": self.max_outstanding,
            "stop_asking": self.stop_asking,
            "cold_start": {
                "active": self.cold_start_active,
                "remaining": self.cold_start_remaining,
                "per_device": self.config.cold_start.per_device,
            },
            "queue": [
                {
                    "task_id": p.spec.task_id,
                    "trial_id": p.spec.trial_id,
                    "family": p.spec.family,
                    "enqueued_at": p.enqueued_at,
                    "estimate": p.estimate.to_dict(),
                }
                for p in self.queue
            ],
            "running": [
                {
                    "task_id": rt.spec.task_id,
                    "trial_id": rt.spec.trial_id,
                    "family": rt.spec.family,
                    "device_id": rt.device_id,
                    "pid": rt.runner.pid,
                    "pgid": rt.runner.pgid,
                    "pid_starttime": rt.runner.pid_starttime,
                    "pid_create_time": rt.runner.pid_create_time,
                    "started_at": rt.started_at,
                    "is_post_head": rt.is_post_head,
                    "estimate": rt.estimate.to_dict(),
                    "command": rt.spec.command,
                }
                for rt in self.running.values()
            ],
            "system": self.admission.snapshot(allocations),
            "watchdog": {
                "below_hard": self._below_hard,
                "last_kill": self._last_kill,
                "hard_bytes": int(self.host_reserve_bytes * float(self.config.host_mem.hard_ratio)),
                "reserve_bytes": self.host_reserve_bytes,
            },
            "scheduler": {
                "placement_policy": self.admission.placement_policy,
                "max_running": self.config.scheduler.max_running,
                "max_running_per_device": self.config.scheduler.max_running_per_device,
                "running_by_device": {
                    device.device_id: self._running_on_device(device.device_id)
                    for device in self.devices
                },
                "min_start_interval_s": float(self.config.min_start_interval_s),
                "last_start_ts": self._last_start_ts or None,
                "next_start_ts": (
                    self._last_start_ts + float(self.config.min_start_interval_s)
                    if self._last_start_ts and float(self.config.min_start_interval_s) > 0
                    else None
                ),
                "start_gate_blocked": not self._can_start_now(),
                "ramp_one_per_device": self.ramp_one_per_device,
                "ramp_done": self._ramp_done,
                "ramp_started": sorted(self._ramp_started),
                "vram_attribution": self.vram_attribution.snapshot(),
                "reservations": self.ledger.snapshot(),
            },
        }
        return state

    def _write_state(self) -> None:
        atomic_write_json(self.config.orchestrator_root / "state.json", self._state_payload())
        self._last_state_write = time.time()

    def _write_state_if_due(self) -> None:
        if time.time() - self._last_state_write >= float(self.config.state_write_interval_s):
            self._write_state()

    # ------------------------------------------------------------------
    def _shutdown(self) -> None:
        self.stop_event.set()
        self.mode = "stopping"
        logger.info("Shutting down dispatcher; cancelling queued and running tasks")
        while self.queue:
            pending = self.queue.pop(0)
            result = self._make_result(
                pending.spec,
                TaskStatus.CANCELLED,
                error_type="cancelled",
                error_message="orchestrator shutdown",
            )
            self.counts.cancelled += 1
            self._set_source_state(pending.spec.task_id, "cancelled")
            self._tell_source(result)
            self._write_index(result, None, pending.estimate)
        self.counts.queued = 0
        for rt in list(self.running.values()):
            rt.runner.terminate("cancelled")
        deadline = time.time() + max(10.0, self.config.runner.term_grace_s + 5.0)
        for rt in list(self.running.values()):
            remaining = max(0.0, deadline - time.time())
            rt.runner.join(timeout=remaining)
        self._drain_results()
        # Any runner that failed to report gets a synthetic cancelled result.
        for rt in list(self.running.values()):
            result = self._make_result(
                rt.spec,
                TaskStatus.CANCELLED,
                error_type="cancelled",
                error_message="orchestrator shutdown",
                device_id=rt.device_id,
            )
            self._finalize_result(result)
        # Defensive cleanup: any reservation whose result path was missed.
        for item in self.ledger.snapshot().get("reservations", []):
            self.ledger.release(str(item["task_id"]))
        if self._system_monitor is not None:
            self._system_monitor.stop()
            self._system_monitor.join(timeout=max(5.0, self.config.monitor.interval_s * 3))
        self.finished = True
        self._write_state()
        if self._index_writer is not None:
            self._index_writer.close()
        if self._decision_writer is not None:
            self._decision_writer.close()
        closer = getattr(self.source, "close", None)
        if closer is not None:
            try:
                closer()
            except Exception:
                pass
        logger.info("Dispatcher stopped: %s", self.counts.to_dict())
