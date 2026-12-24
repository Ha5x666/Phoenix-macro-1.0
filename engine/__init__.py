"""Engine package: state machine, session engine, runner, simulation and CLI."""

from .engine import Engine
from .events import EngineEvent, EventKind, EventSink
from .runner import EngineRunner
from .states import (
    ACTIVE_STATES,
    InvalidTransitionError,
    SessionState,
    StateMachine,
    TransitionRecord,
)

__all__ = [
    "ACTIVE_STATES",
    "Engine",
    "EngineEvent",
    "EngineRunner",
    "EventKind",
    "EventSink",
    "InvalidTransitionError",
    "SessionState",
    "StateMachine",
    "TransitionRecord",
]
