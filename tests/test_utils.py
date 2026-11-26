from __future__ import annotations

import json
from pathlib import Path

from orchestrator import utils


def test_atomic_write_json_retries_permission_error(
    tmp_path: Path, monkeypatch
) -> None:
    real_replace = utils.os.replace
    calls = {"count": 0}

    def flaky_replace(src, dst):
        calls["count"] += 1
        if calls["count"] == 1:
            raise PermissionError("destination is briefly open")
        return real_replace(src, dst)

    monkeypatch.setattr(utils.os, "replace", flaky_replace)
    path = tmp_path / "state.json"
    utils.atomic_write_json(path, {"paused": True})
    assert json.loads(path.read_text(encoding="utf-8")) == {"paused": True}
    assert calls["count"] == 2
