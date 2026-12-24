"""Controller package: abstract interface, simulated and pynput backends."""

from .base import Controller, ControllerError
from .simulated import ControlAction, SimulatedController

__all__ = [
    "ControlAction",
    "Controller",
    "ControllerError",
    "PynputController",
    "SimulatedController",
]


def __getattr__(name: str):  # lazy import so pynput is only loaded when requested
    if name == "PynputController":
        from .pynput_controller import PynputController

        return PynputController
    raise AttributeError(name)
