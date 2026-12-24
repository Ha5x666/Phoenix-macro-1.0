"""Session counters. Confirmed and unconfirmed collection results stay separate."""

from __future__ import annotations

import threading
from typing import Any

_COUNTERS = (
    "frames_processed",
    "field_sessions",
    "route_unverified",
    "controller_commands",
    "targets_reached",
    "movement_pulses",
    "movement_progress",
    "movement_no_progress",
    "verify_pending",
    "navigation_started",
    "navigation_completed",
    "observations_detected",
    "targets_selected",
    "target_switches",
    "collect_attempts",
    "confirmed_collections",
    "unconfirmed_collections",
    "pauses",
    "recoveries",
    "emergency_stops",
    "errors",
)


class SessionStats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: dict[str, int] = {name: 0 for name in _COUNTERS}

    def reset(self) -> None:
        with self._lock:
            for name in _COUNTERS:
                self._values[name] = 0

    def increment(self, name: str, amount: int = 1) -> None:
        if name not in self._values:
            raise KeyError(f"unknown stat counter: {name}")
        with self._lock:
            self._values[name] += int(amount)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            data = dict(self._values)
        data["confirmed_results"] = data["confirmed_collections"]
        data["unconfirmed_results"] = data["unconfirmed_collections"]
        # Failed attempts are attempts whose result could not be confirmed.
        data["failed_collect_attempts"] = data["unconfirmed_collections"]
        return data


__all__ = ["SessionStats"]
