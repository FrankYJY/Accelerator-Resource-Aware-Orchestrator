from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from ..utils import ensure_dir


class JsonlWriter:
    """Append-only JSONL writer with periodic flush.

    Writers are owned by exactly one thread. Partial last lines are tolerated
    by readers; a killed task loses at most the unflushed tail.
    """

    def __init__(self, path: str | Path, flush_every: int = 1) -> None:
        self.path = Path(path)
        ensure_dir(self.path.parent)
        self._fh = open(self.path, "a", encoding="utf-8")
        self._flush_every = max(1, int(flush_every))
        self._count = 0
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock:
            self._fh.write(line + "\n")
            self._count += 1
            if self._count % self._flush_every == 0:
                self._fh.flush()

    def flush(self) -> None:
        with self._lock:
            self._fh.flush()

    def close(self) -> None:
        with self._lock:
            try:
                self._fh.flush()
            finally:
                self._fh.close()

    def __enter__(self) -> "JsonlWriter":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
