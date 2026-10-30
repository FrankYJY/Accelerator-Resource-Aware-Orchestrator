from __future__ import annotations

import queue
from typing import Iterable

from ..types import TaskResult, TaskSpec


class FakeTaskSource:
    """Deterministic source for tests and offline smoke runs."""

    def __init__(
        self,
        specs: Iterable[TaskSpec],
        *,
        baseline_completed: int = 0,
        baseline_asked: int = 0,
    ) -> None:
        self._queue: queue.Queue[TaskSpec | None] = queue.Queue()
        for spec in specs:
            self._queue.put(spec)
        self.told: list[TaskResult] = []
        self.states: dict[str, str] = {}
        self.asked = 0
        self.baseline_completed = baseline_completed
        self.baseline_asked = baseline_asked

    def ask(self) -> TaskSpec | None:
        try:
            spec = self._queue.get_nowait()
        except queue.Empty:
            return None
        if spec is not None:
            self.asked += 1
        return spec

    def tell(self, result: TaskResult) -> None:
        self.told.append(result)

    def update_state(self, task_id: str, state: str) -> None:
        self.states[task_id] = state

    def cumulative_baseline(self, count_mode: str) -> int:
        return self.baseline_asked if count_mode == "asked" else self.baseline_completed

    def fail_running_trials(self) -> int:
        return 0

    def close(self) -> None:
        return None
