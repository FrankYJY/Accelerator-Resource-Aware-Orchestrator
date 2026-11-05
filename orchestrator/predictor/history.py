from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..config import PredictorConfig
from ..types import ResourceDemand, ResourceEstimate, TaskResult, TaskSpec, TaskStatus
from ..utils import MIB, ensure_dir, percentile, read_json, stable_hash

logger = logging.getLogger(__name__)


@dataclass
class HistoryRecord:
    task_id: str
    family: str
    config_hash: str
    config: dict[str, Any]
    status: str
    error_type: str | None
    demand_vram: int
    demand_host: int
    peak_vram: int
    peak_host: int
    duration_s: float | None
    censored: bool
    # False means VRAM could not be attributed (e.g. container PID mismatch).
    # peak_vram then carries the admission estimate, not a measured zero.
    vram_known: bool = False
    vram_source: str | None = None
    # False means host memory was not measured (e.g. summary missing). Older
    # records without this field are treated as unmeasured.
    host_known: bool = False
    host_source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class HistoryStore:
    def __init__(self, root: str | Path) -> None:
        self.path = ensure_dir(Path(root) / "predictor") / "records.jsonl"
        self._records: list[HistoryRecord] = []
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                        self._records.append(HistoryRecord(**data))
                    except (json.JSONDecodeError, TypeError):
                        continue
        except OSError:
            pass

    def add(self, record: HistoryRecord) -> None:
        self._records.append(record)
        ensure_dir(self.path.parent)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record.to_dict(), ensure_ascii=False, default=str) + "\n")

    def all(self) -> list[HistoryRecord]:
        return list(self._records)

    def for_key(self, family: str, config_hash: str) -> list[HistoryRecord]:
        return [r for r in self._records if r.family == family and r.config_hash == config_hash]

    def for_family(self, family: str) -> list[HistoryRecord]:
        return [r for r in self._records if r.family == family]


class HistoryPredictor:
    """Quantile / max-history predictor.

    It deliberately does not predict duration: the user explicitly excluded
    duration from scheduling. Failures are kept as censored observations
    (demand >= observed / estimate at admission time).
    """

    def __init__(self, config: PredictorConfig, experiment_root: str | Path) -> None:
        self.config = config
        self.store = HistoryStore(experiment_root)

    @staticmethod
    def config_hash(config: dict[str, Any]) -> str:
        return stable_hash(config)

    def estimate(self, spec: TaskSpec) -> ResourceEstimate:
        key = self.config_hash(spec.config)
        exact = self.store.for_key(spec.family, key)
        family = self.store.for_family(spec.family)

        if exact and self._has_known(exact):
            vram, host, source, confidence = self._estimate_from(exact, "exact")
        elif family and self._has_known(family):
            vram, host, source, confidence = self._estimate_from(family, "family")
        else:
            vram = int(self.config.default_vram_mib * MIB)
            host = int(self.config.default_host_mib * MIB)
            source = "default"
            confidence = 0.1

        demand = ResourceDemand(
            vram_bytes=int(vram),
            host_mem_bytes=int(host),
            confidence=float(confidence),
            source=source,
        )
        return ResourceEstimate(demand=demand, feasibility="unknown", reason=source)

    @staticmethod
    def _has_known(records: list[HistoryRecord]) -> bool:
        return any(r.host_known or r.vram_known for r in records)

    def _estimate_from(
        self, records: list[HistoryRecord], kind: str
    ) -> tuple[int, int, str, float]:
        if not records:
            return 0, 0, "default", 0.0
        successes = [r for r in records if r.status == TaskStatus.SUCCEEDED.value]
        censored = [r for r in records if r.censored]

        host_values = [r.peak_host for r in successes if r.host_known]
        vram_values = [r.peak_vram for r in successes if r.vram_known]
        host = (
            int(percentile(host_values, 0.95))
            if host_values
            else int(self.config.default_host_mib * MIB * self.config.safety_factor)
        )
        vram = (
            int(percentile(vram_values, 0.95))
            if vram_values
            else int(self.config.default_vram_mib * MIB * self.config.safety_factor)
        )
        if censored:
            # Censored demand is a stable lower bound; do not feed the
            # admission estimate back into it or apply safety repeatedly.
            host = max(host, max(r.demand_host for r in censored))
            vram = max(vram, max(r.demand_vram for r in censored))
        confidence = 0.8 if (host_values or vram_values) else 0.25
        return vram, host, kind, confidence

    # ------------------------------------------------------------------
    def record(self, result: TaskResult, spec: TaskSpec, estimate_used: ResourceEstimate) -> None:
        summary = result.resource_summary or self._read_summary(result)
        vram_source: str | None = None
        host_source: str | None = None
        if summary is None:
            peak_host = int(estimate_used.demand.host_mem_bytes)
            peak_vram = int(estimate_used.demand.vram_bytes)
            host_known = False
            vram_known = False
        else:
            host_stats = summary.get("host_mem_bytes")
            if isinstance(host_stats, dict):
                host_peak = self._stat_peak(summary, "host_mem_bytes")
                host_source = (
                    str(host_stats.get("source"))
                    if host_stats.get("source")
                    else None
                )
            else:
                # Compatibility with the previous summary schema.
                host_peak = self._stat_peak(summary, "host_rss_bytes")
                host_source = "rss" if host_peak is not None else None
            host_known = host_peak is not None
            peak_host = host_peak if host_peak is not None else int(
                estimate_used.demand.host_mem_bytes
            )

            vram_peak = self._stat_peak(summary, "vram_bytes")
            vram_known = vram_peak is not None
            peak_vram = (
                vram_peak
                if vram_peak is not None
                else int(estimate_used.demand.vram_bytes)
            )
            vram_stats = summary.get("vram_bytes")
            if isinstance(vram_stats, dict) and vram_stats.get("source"):
                vram_source = str(vram_stats["source"])

        censored = result.error_type in {"vram_oom", "host_oom_guard"}
        default_host = int(self.config.default_host_mib * MIB)
        default_vram = int(self.config.default_vram_mib * MIB)
        # Unknown measurements never become observed peaks. For censored
        # tasks use a stable default lower bound, not the previous estimate.
        demand_host = int(peak_host) if host_known else default_host
        demand_vram = int(peak_vram) if vram_known else default_vram
        if not censored:
            demand_host = int(peak_host)
            demand_vram = int(peak_vram)
        record = HistoryRecord(
            task_id=result.task_id,
            family=spec.family,
            config_hash=self.config_hash(spec.config),
            config=dict(spec.config),
            status=result.status.value,
            error_type=result.error_type,
            demand_vram=int(demand_vram),
            demand_host=int(demand_host),
            peak_vram=int(peak_vram),
            peak_host=int(peak_host),
            duration_s=result.duration_s,
            censored=bool(censored),
            vram_known=bool(vram_known),
            vram_source=vram_source,
            host_known=bool(host_known),
            host_source=host_source,
        )
        self.store.add(record)

    @staticmethod
    def _stat_peak(summary: dict[str, Any] | None, key: str) -> int | None:
        """Return a measured peak, or None when the stat is missing/unknown.

        None is distinct from a real 0 (e.g. a task that allocated no VRAM).
        """
        if not summary:
            return None
        item = summary.get(key)
        if isinstance(item, dict):
            value = item.get("peak")
            if value is None:
                return None
        else:
            value = item
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _read_summary(result: TaskResult) -> dict[str, Any] | None:
        if result.workdir is None:
            return None
        return read_json(Path(result.workdir) / "resource_monitor" / "summary.json", None)
