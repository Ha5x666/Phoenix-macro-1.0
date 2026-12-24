"""Engine package: state machine, session engine, runner, simulation and CLI."""

from .engine import Engine
from .events import EngineEvent, EventKind, EventSink
from .live_vision import LiveVisionSession, LiveVisionSnapshot
from .pipeline import LatestFramePipeline, PipelineSnapshot
from .preflight import (
    PreflightCheck,
    RealModeReadiness,
    check_real_mode_readiness,
)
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
    "LatestFramePipeline",
    "LiveVisionSession",
    "LiveVisionSnapshot",
    "PipelineSnapshot",
    "PreflightCheck",
    "RealModeReadiness",
    "SessionState",
    "StateMachine",
    "TransitionRecord",
    "check_real_mode_readiness",
]
