"""Finite state machine for a Bees Farm session."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SessionState(str, Enum):
    IDLE = "IDLE"
    NAVIGATING = "NAVIGATING"
    FARMING = "FARMING"
    TARGETING = "TARGETING"
    COLLECTING = "COLLECTING"
    VERIFYING = "VERIFYING"
    PAUSED = "PAUSED"
    RECOVERING = "RECOVERING"
    STOPPED = "STOPPED"


ACTIVE_STATES = frozenset(
    {
        SessionState.NAVIGATING,
        SessionState.FARMING,
        SessionState.TARGETING,
        SessionState.COLLECTING,
        SessionState.VERIFYING,
    }
)

# FR/architecture state graph.  PAUSED may resume into the captured active
# state, but never into RECOVERING directly unless a fault happened while paused.
TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    SessionState.IDLE: frozenset({SessionState.NAVIGATING, SessionState.STOPPED}),
    SessionState.NAVIGATING: frozenset(
        {SessionState.FARMING, SessionState.PAUSED, SessionState.RECOVERING, SessionState.STOPPED}
    ),
    SessionState.FARMING: frozenset(
        {SessionState.TARGETING, SessionState.PAUSED, SessionState.RECOVERING, SessionState.STOPPED}
    ),
    SessionState.TARGETING: frozenset(
        {
            SessionState.COLLECTING,
            SessionState.FARMING,
            SessionState.PAUSED,
            SessionState.RECOVERING,
            SessionState.STOPPED,
        }
    ),
    SessionState.COLLECTING: frozenset(
        {SessionState.VERIFYING, SessionState.PAUSED, SessionState.RECOVERING, SessionState.STOPPED}
    ),
    SessionState.VERIFYING: frozenset(
        {SessionState.FARMING, SessionState.PAUSED, SessionState.RECOVERING, SessionState.STOPPED}
    ),
    SessionState.PAUSED: frozenset(
        {
            SessionState.NAVIGATING,
            SessionState.FARMING,
            SessionState.TARGETING,
            SessionState.COLLECTING,
            SessionState.VERIFYING,
            SessionState.RECOVERING,
            SessionState.STOPPED,
        }
    ),
    SessionState.RECOVERING: frozenset({SessionState.STOPPED}),
    SessionState.STOPPED: frozenset({SessionState.NAVIGATING}),
}


class InvalidTransitionError(RuntimeError):
    """Transition is not allowed by the state graph."""


@dataclass(frozen=True)
class TransitionRecord:
    sequence: int
    from_state: SessionState
    to_state: SessionState
    reason: str
    timestamp: float


class StateMachine:
    def __init__(self) -> None:
        self._state = SessionState.IDLE
        self._history: list[TransitionRecord] = []

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def history(self) -> list[TransitionRecord]:
        return list(self._history)

    def can_transition(self, next_state: SessionState) -> bool:
        return next_state in TRANSITIONS.get(self._state, frozenset())

    def transition(self, next_state: SessionState, reason: str = "", timestamp: float = 0.0) -> TransitionRecord:
        if not isinstance(next_state, SessionState):
            raise InvalidTransitionError(f"unknown state: {next_state!r}")
        if next_state not in TRANSITIONS.get(self._state, frozenset()):
            raise InvalidTransitionError(
                f"transition {self._state.value} -> {next_state.value} is not allowed ({reason})"
            )
        return self._apply(next_state, reason, timestamp)

    def force_stop(self, reason: str = "safe_stop", timestamp: float = 0.0) -> TransitionRecord:
        """Safety valve used only when normal transition handling failed."""
        return self._apply(SessionState.STOPPED, reason, timestamp)

    def _apply(self, next_state: SessionState, reason: str, timestamp: float) -> TransitionRecord:
        previous = self._state
        self._state = next_state
        record = TransitionRecord(
            sequence=len(self._history) + 1,
            from_state=previous,
            to_state=next_state,
            reason=reason,
            timestamp=float(timestamp),
        )
        self._history.append(record)
        return record


__all__ = [
    "ACTIVE_STATES",
    "InvalidTransitionError",
    "SessionState",
    "StateMachine",
    "TRANSITIONS",
    "TransitionRecord",
]
