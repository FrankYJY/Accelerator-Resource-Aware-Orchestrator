from __future__ import annotations

import json
from pathlib import Path

from orchestrator.dashboard.resource.app import create_app
from orchestrator.dashboard.resource.throughput import compute_throughput


def test_throughput_endpoint_wiring(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    (root / "resource_monitor").mkdir(parents=True)
    (root / "orchestrator").mkdir(parents=True)
    rows = [
        {"status": "succeeded", "started_at": 0, "ended_at": 100},
        {"status": "failed", "started_at": 0, "ended_at": 200},
    ]
    (root / "resource_monitor" / "index.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )
    (root / "orchestrator" / "state.json").write_text(
        json.dumps({"ts": 100, "started_at": 0}), encoding="utf-8"
    )
    app = create_app(root)
    route = next(route for route in app.routes if getattr(route, "path", None) == "/api/throughput")
    response = route.endpoint(window_s=3600, max_points=100)
    payload = json.loads(response.body)
    assert payload["unit"] == "trials/hour"
    assert payload["completed_total"] == 1
    assert payload["points"][-1]["throughput_per_hour"] == 36.0


def test_throughput_empty_index() -> None:
    payload = compute_throughput([], state={"ts": 100.0})
    assert payload["window_s"] == 3600
    assert payload["unit"] == "trials/hour"
    assert payload["points"] == []
    assert payload["completed_total"] == 0


def test_throughput_cumulative_and_one_hour_window() -> None:
    rows = [
        {"status": "succeeded", "started_at": 0, "ended_at": 100},
        {"status": "succeeded", "started_at": 0, "ended_at": 200},
        {"status": "failed", "started_at": 0, "ended_at": 300},
        {"status": "succeeded", "started_at": 0, "ended_at": 3900},
    ]
    payload = compute_throughput(
        rows,
        state={"started_at": 0, "ts": 4000, "mode": "done"},
        window_s=3600,
        max_points=100,
    )
    assert payload["completed_total"] == 3
    assert payload["study_start"] == 0
    assert payload["end"] == 4000
    last = payload["points"][-1]
    assert last["completed"] == 3
    assert last["completed_in_window"] == 1
    assert last["throughput_per_hour"] == 1.0
    assert all("throughput_per_hour" in point for point in payload["points"])


def test_throughput_uses_actual_first_window() -> None:
    rows = [{"status": "succeeded", "started_at": 0, "ended_at": 100}]
    payload = compute_throughput(
        rows, state={"ts": 100}, window_s=3600, max_points=50
    )
    last = payload["points"][-1]
    assert last["completed"] == 1
    assert last["completed_in_window"] == 1
    # 1 completion / 100s actual elapsed, not 1 / 3600.
    assert last["throughput_per_hour"] == 36.0


def test_throughput_clamps_window_and_point_count() -> None:
    rows = [
        {"status": "succeeded", "started_at": 0, "ended_at": 100},
        {"status": "succeeded", "started_at": 0, "ended_at": 200},
    ]
    payload = compute_throughput(rows, state={"ts": 200}, window_s=1, max_points=1)
    assert payload["window_s"] == 60
    assert len(payload["points"]) <= 50


def test_throughput_without_state_ends_at_last_completion() -> None:
    rows = [
        {"status": "succeeded", "started_at": 0, "ended_at": 100},
        {"status": "succeeded", "started_at": 0, "ended_at": 200},
    ]
    payload = compute_throughput(rows, max_points=100)
    assert payload["end"] == 200
    assert payload["points"][-1]["completed"] == 2
