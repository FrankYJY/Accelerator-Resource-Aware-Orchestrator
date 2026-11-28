"""Derive study completion/throughput series from index.jsonl.

The index is the only durable history of terminal tasks.  Throughput uses the
completion timestamp (``ended_at``) of successful tasks and a rolling window;
failed/skipped/cancelled tasks are excluded from the completed count.
"""

from __future__ import annotations

import bisect
from typing import Any, Iterable

_ONE_HOUR = 3600
_NICE_STEPS = (
    1,
    5,
    10,
    15,
    30,
    60,
    120,
    300,
    600,
    900,
    1800,
    3600,
    7200,
    14400,
    21600,
    43200,
    86400,
    172800,
    604800,
)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _nice_step(span: float, max_points: int) -> float:
    if span <= 0:
        return 1.0
    raw = span / max(1, max_points - 1)
    for step in _NICE_STEPS:
        if step >= raw:
            return float(step)
    return raw


def _point(
    events: list[float],
    t: float,
    study_start: float,
    window_s: int,
) -> dict[str, Any]:
    completed = bisect.bisect_right(events, t)
    window_start = max(study_start, t - window_s)
    in_window = completed - bisect.bisect_right(events, window_start)
    elapsed = max(1.0, t - window_start)
    return {
        "ts": round(t, 3),
        "completed": completed,
        "completed_in_window": in_window,
        "throughput_per_hour": round(in_window / elapsed * _ONE_HOUR, 3),
    }


def compute_throughput(
    rows: Iterable[dict[str, Any]],
    *,
    state: dict[str, Any] | None = None,
    window_s: int = _ONE_HOUR,
    max_points: int = 600,
) -> dict[str, Any]:
    """Return a time series of cumulative completed and rolling throughput.

    ``window_s`` and ``max_points`` are clamped to sane bounds.  The curve ends
    at ``max(last_completed, state.ts)`` so a live study decays to 0 when no
    new tasks finish, while a finished run does not grow an artificial tail.
    """
    window_s = max(60, min(int(window_s), 7 * 86400))
    max_points = max(50, min(int(max_points), 2000))

    events: list[float] = []
    study_start: float | None = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        started = _number(row.get("started_at"))
        if started is not None:
            study_start = (
                started if study_start is None else min(study_start, started)
            )
        if str(row.get("status")) != "succeeded":
            continue
        ended = _number(row.get("ended_at"))
        if ended is not None:
            events.append(ended)
    events.sort()

    state = state if isinstance(state, dict) else {}
    state_start = _number(state.get("started_at"))
    if state_start is not None:
        study_start = (
            state_start if study_start is None else min(study_start, state_start)
        )
    state_ts = _number(state.get("ts"))

    payload: dict[str, Any] = {
        "window_s": window_s,
        "unit": "trials/hour",
        "completed_total": len(events),
        "study_start": study_start,
        "end": state_ts,
        "points": [],
    }
    if not events:
        return payload

    if study_start is None:
        study_start = events[0]
    end = max(events[-1], state_ts or 0.0)
    if end <= study_start:
        end = study_start + 1.0

    step = _nice_step(end - study_start, max_points)
    points: list[dict[str, Any]] = []
    t = study_start
    while t < end:
        points.append(_point(events, t, study_start, window_s))
        t += step
    if not points or points[-1]["ts"] < round(end, 3):
        points.append(_point(events, end, study_start, window_s))

    payload["study_start"] = study_start
    payload["end"] = end
    payload["points"] = points
    return payload
