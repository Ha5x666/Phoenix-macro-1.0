"""Abstract input-controller interface.

Navigation and the engine depend only on this interface.  Platform-specific
implementations (simulated, pynput) live in sibling modules.
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class ControllerError(RuntimeError):
    """Any failure while sending or releasing input."""


class Controller(ABC):
    @abstractmethod
    def cursor_position(self) -> tuple[float, float]:
        """Current cursor position in screen coordinates."""

    @abstractmethod
    def move_mouse_to(self, x: float, y: float) -> None:
        """Move the cursor to absolute screen coordinates."""

    @abstractmethod
    def click(self, button: str = "left") -> None:
        """Click a mouse button at the current cursor position."""

    @abstractmethod
    def key_down(self, key: str) -> None:
        """Press and hold a key."""

    @abstractmethod
    def key_up(self, key: str) -> None:
        """Release a key."""

    @abstractmethod
    def tap_key(self, key: str) -> None:
        """Press and release a key once."""

    @abstractmethod
    def release_all(self) -> None:
        """Release every key currently held by this controller.

        Must be safe to call repeatedly and from cleanup paths.
        """

    def close(self) -> None:
        """Release resources; defaults to releasing held input."""
        self.release_all()


__all__ = ["Controller", "ControllerError"]
