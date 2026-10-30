from __future__ import annotations

from typing import Protocol

from ..types import TaskResult, TaskSpec


class TaskSource(Protocol):
    """Minimal HPO adapter contract.

    ask() returns one TaskSpec or None when the study is exhausted/stopped.
    tell() reports the final outcome. update_state() is optional and used to
    annotate queued/running states for dashboards.
    """

    def ask(self) -> TaskSpec | None: ...

    def tell(self, result: TaskResult) -> None: ...

    def update_state(self, task_id: str, state: str) -> None: ...

    def close(self) -> None: ...
