"""Controller package: abstract interface, simulated and pynput backends."""

from .base import Controller, ControllerError
from .diagnostics import (
    DIAGNOSTIC_ACTIONS,
    ControllerDiagnostics,
    DiagnosticResult,
)
from .observed import ControllerCommand, InstrumentedController
from .movement import (
    CAMERA_KEYS,
    DIRECTION_KEYS,
    FrameProgressFeedback,
    MovementFeedbackResult,
    MovementSupervisor,
)
from .simulated import ControlAction, SimulatedController

__all__ = [
    "CAMERA_KEYS",
    "DIAGNOSTIC_ACTIONS",
    "ControlAction",
    "Controller",
    "ControllerCommand",
    "ControllerDiagnostics",
    "ControllerError",
    "DIRECTION_KEYS",
    "DiagnosticResult",
    "FrameProgressFeedback",
    "InstrumentedController",
    "MovementFeedbackResult",
    "MovementSupervisor",
    "PynputController",
    "SimulatedController",
]


def __getattr__(name: str):
    if name == "PynputController":
        from .pynput_controller import PynputController

        return PynputController
    raise AttributeError(name)
