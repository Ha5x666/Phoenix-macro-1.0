"""Deterministic in-memory controller for tests and the simulator."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from typing import Any, Callable

from .base import Controller, ControllerError


@dataclass(frozen=True)
class ControlAction:
    kind: str
    key: str | None = None
    x: float | None = None
    y: float | None = None
    button: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "key": self.key, "x": self.x, "y": self.y, "button": self.button}


class SimulatedController(Controller):
    """Records every action; never touches the real OS input state."""

    def __init__(
        self,
        initial_cursor: tuple[float, float] = (0.0, 0.0),
        *,
        on_action: Callable[[ControlAction], None] | None = None,
    ) -> None:
        self._cursor = (float(initial_cursor[0]), float(initial_cursor[1]))
        self._held_keys: set[str] = set()
        self._actions: list[ControlAction] = []
        self._fail_once: set[str] = set()
        self._on_action = on_action
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ test helpers
    def fail_next(self, action: str) -> None:
        """Raise ControllerError once on the next call to ``action``."""
        with self._lock:
            self._fail_once.add(action)

    @property
    def actions(self) -> list[ControlAction]:
        with self._lock:
            return list(self._actions)

    @property
    def held_keys(self) -> set[str]:
        with self._lock:
            return set(self._held_keys)

    @property
    def release_all_calls(self) -> int:
        with self._lock:
            return sum(1 for action in self._actions if action.kind == "release_all")

    def clear_actions(self) -> None:
        with self._lock:
            self._actions.clear()

    # ------------------------------------------------------------------ helpers
    def _record(self, action: ControlAction) -> None:
        with self._lock:
            self._actions.append(action)
        if self._on_action is not None:
            self._on_action(action)

    def _maybe_fail(self, action: str) -> None:
        with self._lock:
            if action in self._fail_once:
                self._fail_once.discard(action)
                raise ControllerError(f"simulated {action} failure")

    # ------------------------------------------------------------------ Controller
    def cursor_position(self) -> tuple[float, float]:
        with self._lock:
            self._maybe_fail("cursor_position")
            return self._cursor

    def move_mouse_to(self, x: float, y: float) -> None:
        if not math.isfinite(x) or not math.isfinite(y):
            raise ControllerError("mouse coordinates must be finite")
        with self._lock:
            self._maybe_fail("move_mouse_to")
            self._cursor = (float(x), float(y))
            self._record(ControlAction("move_mouse_to", x=float(x), y=float(y)))

    def click(self, button: str = "left") -> None:
        if button not in ("left", "right", "middle"):
            raise ControllerError(f"unsupported mouse button '{button}'")
        with self._lock:
            self._maybe_fail("click")
            self._record(ControlAction("click", button=button, x=self._cursor[0], y=self._cursor[1]))

    def key_down(self, key: str) -> None:
        if not key:
            raise ControllerError("key must not be empty")
        with self._lock:
            self._maybe_fail("key_down")
            self._held_keys.add(key)
            self._record(ControlAction("key_down", key=key))

    def key_up(self, key: str) -> None:
        if not key:
            raise ControllerError("key must not be empty")
        with self._lock:
            self._maybe_fail("key_up")
            self._held_keys.discard(key)
            self._record(ControlAction("key_up", key=key))

    def tap_key(self, key: str) -> None:
        if not key:
            raise ControllerError("key must not be empty")
        with self._lock:
            self._maybe_fail("tap_key")
            self._record(ControlAction("tap_key", key=key))

    def release_all(self) -> None:
        with self._lock:
            self._held_keys.clear()
            self._record(ControlAction("release_all"))


__all__ = ["ControlAction", "SimulatedController"]
