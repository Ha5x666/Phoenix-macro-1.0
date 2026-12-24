"""Real keyboard/mouse adapter built on pynput.

Only normal OS-level input events are emitted.  No game process is accessed,
modified or injected.  On macOS the application needs Accessibility
permission; failures are converted to :class:`ControllerError`.
"""

from __future__ import annotations

import math
import threading
from typing import Any

from .base import Controller, ControllerError

_SPECIAL_KEYS_ATTRS = {
    "alt": "alt",
    "alt_l": "alt_l",
    "alt_r": "alt_r",
    "backspace": "backspace",
    "caps_lock": "caps_lock",
    "cmd": "cmd",
    "cmd_l": "cmd_l",
    "cmd_r": "cmd_r",
    "ctrl": "ctrl",
    "ctrl_l": "ctrl_l",
    "ctrl_r": "ctrl_r",
    "delete": "delete",
    "down": "down",
    "end": "end",
    "enter": "enter",
    "esc": "esc",
    "f1": "f1",
    "f2": "f2",
    "f3": "f3",
    "f4": "f4",
    "f5": "f5",
    "f6": "f6",
    "f7": "f7",
    "f8": "f8",
    "f9": "f9",
    "f10": "f10",
    "f11": "f11",
    "f12": "f12",
    "home": "home",
    "left": "left",
    "page_down": "page_down",
    "page_up": "page_up",
    "right": "right",
    "shift": "shift",
    "shift_l": "shift_l",
    "shift_r": "shift_r",
    "space": "space",
    "spacebar": "space",
    "tab": "tab",
    "up": "up",
}


class PynputController(Controller):
    """Thread-safe OS input controller using pynput."""

    def __init__(self) -> None:
        try:
            from pynput import keyboard, mouse  # type: ignore
        except Exception as exc:  # pragma: no cover - platform dependent
            raise ControllerError(f"pynput is not available: {exc}") from exc
        self._keyboard_module = keyboard
        self._mouse_module = mouse
        try:
            self._mouse = mouse.Controller()
            self._keyboard = keyboard.Controller()
        except Exception as exc:  # pragma: no cover - platform dependent
            raise ControllerError(f"cannot initialise pynput controller: {exc}") from exc
        self._held: set[str] = set()
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ key mapping
    def _resolve_key(self, key: str) -> Any:
        if not isinstance(key, str) or not key:
            raise ControllerError("key must be a non-empty string")
        lowered = key.lower()
        attr = _SPECIAL_KEYS_ATTRS.get(lowered)
        if attr is not None:
            resolved = getattr(self._keyboard_module.Key, attr, None)
            if resolved is None:
                raise ControllerError(f"key '{key}' is not supported by pynput on this platform")
            return resolved
        if len(key) == 1:
            return key
        raise ControllerError(f"unsupported key name '{key}'")

    def _resolve_button(self, button: str) -> Any:
        try:
            return {
                "left": self._mouse_module.Button.left,
                "right": self._mouse_module.Button.right,
                "middle": self._mouse_module.Button.middle,
            }[button]
        except KeyError as exc:
            raise ControllerError(f"unsupported mouse button '{button}'") from exc

    # ------------------------------------------------------------------ Controller
    def cursor_position(self) -> tuple[float, float]:
        with self._lock:
            try:
                position = self._mouse.position
                return (float(position[0]), float(position[1]))
            except Exception as exc:
                raise ControllerError(f"cannot read cursor position: {exc}") from exc

    def move_mouse_to(self, x: float, y: float) -> None:
        if not math.isfinite(x) or not math.isfinite(y):
            raise ControllerError("mouse coordinates must be finite")
        with self._lock:
            try:
                self._mouse.position = (int(round(x)), int(round(y)))
            except Exception as exc:
                raise ControllerError(f"cannot move mouse: {exc}") from exc

    def click(self, button: str = "left") -> None:
        with self._lock:
            try:
                self._mouse.click(self._resolve_button(button))
            except ControllerError:
                raise
            except Exception as exc:
                raise ControllerError(f"cannot click mouse: {exc}") from exc

    def key_down(self, key: str) -> None:
        with self._lock:
            resolved = self._resolve_key(key)
            try:
                self._keyboard.press(resolved)
            except Exception as exc:
                raise ControllerError(f"cannot press key '{key}': {exc}") from exc
            self._held.add(key)

    def key_up(self, key: str) -> None:
        with self._lock:
            resolved = self._resolve_key(key)
            try:
                self._keyboard.release(resolved)
            except Exception as exc:
                raise ControllerError(f"cannot release key '{key}': {exc}") from exc
            self._held.discard(key)

    def tap_key(self, key: str) -> None:
        with self._lock:
            resolved = self._resolve_key(key)
            try:
                self._keyboard.press(resolved)
            except Exception as exc:
                raise ControllerError(f"cannot press key '{key}': {exc}") from exc
            try:
                self._keyboard.release(resolved)
            except Exception as exc:
                # Best-effort cleanup; key_up is attempted even after press errors.
                try:
                    self._keyboard.release(resolved)
                except Exception:
                    pass
                raise ControllerError(f"cannot release key '{key}': {exc}") from exc

    def release_all(self) -> None:
        with self._lock:
            keys = list(self._held)
            self._held.clear()
            errors: list[str] = []
            for key in keys:
                try:
                    self._keyboard.release(self._resolve_key(key))
                except Exception as exc:  # keep releasing the rest
                    errors.append(f"{key}: {exc}")
            if errors:
                raise ControllerError("failed to release held keys: " + "; ".join(errors))


__all__ = ["PynputController"]
