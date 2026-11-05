from __future__ import annotations

import json
from pathlib import Path

from orchestrator.config import PredictorConfig
from orchestrator.predictor.history import HistoryPredictor
from orchestrator.types import ResourceEstimate, ResourceDemand, TaskResult, TaskSpec, TaskStatus

MIB = 1024**2


def _spec(tmp_path: Path, value: int = 1) -> TaskSpec:
    return TaskSpec(
        task_id=f"t{value}",
        command=["true"],
        workdir=tmp_path / f"task{value}",
        family="f",
        config={"x": value},
    )


def _success(spec: TaskSpec, host_peak: int, vram_peak: int) -> TaskResult:
    return TaskResult(
        task_id=spec.task_id,
        status=TaskStatus.SUCCEEDED,
        objectives=(1.0,),
        workdir=spec.workdir,
        resource_summary={
            "host_rss_bytes": {"peak": host_peak},
            "vram_bytes": {"peak": vram_peak},
        },
        family=spec.family,
    )


def test_default_then_exact_history(tmp_path: Path) -> None:
    predictor = HistoryPredictor(
        PredictorConfig(default_host_mib=100, default_vram_mib=50), tmp_path
    )
    spec = _spec(tmp_path)
    est = predictor.estimate(spec)
    assert est.demand.host_mem_bytes == 100 * MIB
    assert est.demand.vram_bytes == 50 * MIB
    assert est.demand.source == "default"

    predictor.record(_success(spec, 200 * MIB, 80 * MIB), spec, est)
    est2 = predictor.estimate(spec)
    assert est2.demand.host_mem_bytes == 200 * MIB
    assert est2.demand.vram_bytes == 80 * MIB
    assert est2.demand.source == "exact"


def test_quantile_and_reload(tmp_path: Path) -> None:
    predictor = HistoryPredictor(PredictorConfig(), tmp_path)
    spec = _spec(tmp_path, 2)
    base = ResourceEstimate(ResourceDemand())
    for peak in (100, 200, 300, 400, 500):
        predictor.record(_success(spec, peak * MIB, peak * MIB), spec, base)
    est = predictor.estimate(spec)
    # p95 of 100..500 is 480 MiB.
    assert 470 * MIB <= est.demand.host_mem_bytes <= 500 * MIB

    reloaded = HistoryPredictor(PredictorConfig(), tmp_path)
    est2 = reloaded.estimate(spec)
    assert est2.demand.host_mem_bytes == est.demand.host_mem_bytes


def test_unknown_vram_uses_estimate_not_zero(tmp_path: Path) -> None:
    predictor = HistoryPredictor(PredictorConfig(), tmp_path)
    spec = _spec(tmp_path, 4)
    used = ResourceEstimate(ResourceDemand(vram_bytes=500 * MIB, host_mem_bytes=600 * MIB))
    result = TaskResult(
        task_id=spec.task_id,
        status=TaskStatus.SUCCEEDED,
        objectives=(1.0,),
        workdir=spec.workdir,
        resource_summary={
            "host_rss_bytes": {"peak": 200 * MIB},
            "vram_bytes": {"peak": None, "source": "unknown"},
        },
        family=spec.family,
    )
    predictor.record(result, spec, used)
    record = predictor.store.all()[-1]
    assert record.peak_vram == 500 * MIB
    assert record.vram_known is False
    assert record.vram_source == "unknown"
    est = predictor.estimate(spec)
    assert est.demand.vram_bytes >= 500 * MIB


def test_unmeasured_host_is_not_used_as_measured(tmp_path: Path) -> None:
    predictor = HistoryPredictor(
        PredictorConfig(default_host_mib=100, default_vram_mib=50), tmp_path
    )
    spec = _spec(tmp_path, 5)
    used = ResourceEstimate(ResourceDemand(host_mem_bytes=999 * MIB, vram_bytes=80 * MIB))
    result = TaskResult(
        task_id=spec.task_id,
        status=TaskStatus.SUCCEEDED,
        objectives=(1.0,),
        workdir=spec.workdir,
        resource_summary={
            "host_mem_bytes": {"peak": None, "source": "unknown"},
            "vram_bytes": {"peak": 80 * MIB, "source": "pid"},
        },
        family=spec.family,
    )
    predictor.record(result, spec, used)
    record = predictor.store.all()[-1]
    assert record.host_known is False
    est = predictor.estimate(spec)
    # Host falls back to the configured default, not the 999 MiB estimate.
    assert est.demand.host_mem_bytes < 200 * MIB


def test_legacy_zero_records_are_not_measured(tmp_path: Path) -> None:
    predictor = HistoryPredictor(
        PredictorConfig(default_host_mib=100, default_vram_mib=50), tmp_path
    )
    spec = _spec(tmp_path, 6)
    path = tmp_path / "predictor" / "records.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy = {
        "task_id": "old",
        "family": spec.family,
        "config_hash": HistoryPredictor.config_hash(spec.config),
        "config": spec.config,
        "status": TaskStatus.SUCCEEDED.value,
        "error_type": None,
        "demand_vram": 0,
        "demand_host": 0,
        "peak_vram": 0,
        "peak_host": 0,
        "duration_s": 1.0,
        "censored": False,
    }
    path.write_text(json.dumps(legacy) + "\n", encoding="utf-8")
    est = predictor.estimate(spec)
    assert est.demand.source == "default"
    assert est.demand.host_mem_bytes == 100 * MIB
    assert est.demand.vram_bytes == 50 * MIB


def test_censored_uses_observed_lower_bound_without_ratchet(tmp_path: Path) -> None:
    predictor = HistoryPredictor(PredictorConfig(), tmp_path)
    spec = _spec(tmp_path, 7)
    used = ResourceEstimate(ResourceDemand(vram_bytes=500 * MIB, host_mem_bytes=600 * MIB))
    failed = TaskResult(
        task_id=spec.task_id,
        status=TaskStatus.FAILED,
        error_type="host_oom_guard",
        workdir=spec.workdir,
        resource_summary={
            "host_mem_bytes": {"peak": 100 * MIB, "source": "pss"},
            "vram_bytes": {"peak": 50 * MIB, "source": "pid"},
        },
        family=spec.family,
    )
    predictor.record(failed, spec, used)
    record = predictor.store.all()[-1]
    assert record.demand_host == 100 * MIB
    assert record.demand_vram == 50 * MIB
    assert record.host_known is True


def test_failure_is_censored(tmp_path: Path) -> None:
    predictor = HistoryPredictor(PredictorConfig(), tmp_path)
    spec = _spec(tmp_path, 3)
    used = ResourceEstimate(ResourceDemand(vram_bytes=500 * MIB, host_mem_bytes=600 * MIB))
    failed = TaskResult(
        task_id=spec.task_id,
        status=TaskStatus.FAILED,
        error_type="vram_oom",
        workdir=spec.workdir,
        resource_summary={"vram_bytes": {"peak": 100 * MIB}, "host_rss_bytes": {"peak": 100 * MIB}},
        family=spec.family,
    )
    predictor.record(failed, spec, used)
    est = predictor.estimate(spec)
    assert est.demand.vram_bytes >= 500 * MIB
    assert est.demand.host_mem_bytes >= 600 * MIB
