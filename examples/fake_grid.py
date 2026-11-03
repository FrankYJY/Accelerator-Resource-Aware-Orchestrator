"""Grid-mode adapter example.

Grid mode needs only ``grid() -> list[dict]`` and ``build_task``.
``suggest`` is not used; see ``fake_search.py`` for the Optuna/TPE example.

The two modes may share one adapter module (just provide both functions), or
use separate modules like these examples. ``source.kind`` selects the entry
point, so the task construction contract is unchanged.
"""

from __future__ import annotations

from examples.fake_search import build_task

# Re-exported so a config with source.module=examples.fake_grid and
# source.build_task=build_task works without a second implementation.
__all__ = ["build_task", "grid"]


def grid() -> list[dict]:
    """Finite combinations; each is attempted once per replicate."""
    return [
        {"sleep_s": 0.3, "mem_mb": 16, "score": 0.1, "fail": False},
        {"sleep_s": 0.4, "mem_mb": 32, "score": 0.2, "fail": False},
        {"sleep_s": 0.5, "mem_mb": 64, "score": 0.3, "fail": False},
    ]
