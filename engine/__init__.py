"""Engine package: state machine, session engine, runner, simulation and CLI."""

from .engine import Engine
from .events import EngineEvent, EventKind, EventSink
from .live_vision import LiveVisionSession, LiveVisionSnapshot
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
    "LiveVisionSession",
    "LiveVisionSnapshot",
    "SessionState",
    "StateMachine",
    "TransitionRecord",
]
