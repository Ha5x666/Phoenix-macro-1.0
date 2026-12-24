"""Engine event definitions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


class EventKind:
    STATE_CHANGED = "state_changed"
    ROUTE_SELECTED = "route_selected"
    NAVIGATION_STARTED = "navigation_started"
    NAVIGATION_ARRIVED = "navigation_arrived"
    TARGETS_OBSERVED = "targets_observed"
    TARGET_SELECTED = "target_selected"
    TARGET_SWITCHED = "target_switched"
    TARGET_LOST = "target_lost"
    COLLECT_ATTEMPT = "collect_attempt"
    COLLECT_CONFIRMED = "collect_confirmed"
    COLLECT_UNCONFIRMED = "collect_unconfirmed"
    PAUSED = "paused"
    RESUMED = "resumed"
    STOPPED = "stopped"
    FAULT = "fault"
    ERROR = "error"
    WAITING_FOR_FOCUS = "waiting_for_focus"
    FOCUS_ACQUIRED = "focus_acquired"


@dataclass(frozen=True)
class EngineEvent:
    kind: str
    message: str
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: float = 0.0
    state: str = ""
    wall_time: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        data = {
            "kind": self.kind,
            "message": self.message,
            "data": self.data,
            "timestamp": self.timestamp,
            "state": self.state,
        }
        if self.wall_time:
            data["wall_time"] = self.wall_time
        return data


EventSink = Callable[[EngineEvent], None]

__all__ = ["EngineEvent", "EventKind", "EventSink"]
