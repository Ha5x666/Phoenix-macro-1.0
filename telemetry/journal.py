"""Thread-safe JSONL event journal (state changes, detections, attempts, errors)."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any


def _json_default(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if isinstance(value, tuple):
        return list(value)
    return str(value)


class EventJournal:
    """Append-only JSON Lines journal plus a bounded in-memory tail.

    Each record contains the engine event fields, a monotonic timestamp and a
    wall-clock ``wall_time`` for correlating with external logs.
    """

    def __init__(self, path: Path | str | None = None, *, memory_limit: int = 2000) -> None:
        self.path = Path(path) if path is not None else None
        self._memory: deque[dict[str, Any]] = deque(maxlen=max(1, int(memory_limit)))
        self._lock = threading.Lock()
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event: Any) -> dict[str, Any]:
        entry = {
            "wall_time": time.time(),
            "timestamp": float(getattr(event, "timestamp", 0.0)),
            "kind": str(getattr(event, "kind", "unknown")),
            "state": str(getattr(event, "state", "")),
            "message": str(getattr(event, "message", "")),
            "data": getattr(event, "data", {}) or {},
        }
        line = json.dumps(entry, ensure_ascii=False, default=_json_default)
        with self._lock:
            self._memory.append(entry)
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(line + "\n")
        return entry

    @property
    def entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._memory)

    def clear_memory(self) -> None:
        with self._lock:
            self._memory.clear()

    def close(self) -> None:
        # The journal opens the file per record, so nothing must be flushed.
        pass


__all__ = ["EventJournal"]
