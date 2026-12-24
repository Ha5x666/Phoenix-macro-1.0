"""Independent controller diagnostic actions (no full gathering cycle).

Each action sends ordinary keyboard/mouse commands through the Controller
interface (or records them on the simulated controller).  Results explicitly
say that the command was sent; they never claim that the character moved.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

from .base import Controller, ControllerError
from .movement import CAMERA_KEYS, DIRECTION_KEYS

DIAGNOSTIC_ACTIONS: tuple[str, ...] = (
    "forward",
    "back",
    "left",
    "right",
    "stop",
    "camera_left",
    "camera_right",
    "sequence",
)


@dataclass(frozen=True)
class DiagnosticResult:
    action: str
    phase: str  # "started" | "completed" | "stopped" | "error"
    keys: tuple[str, ...] = ()
    sent: bool = False
    movement_verified: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "phase": self.phase,
            "keys": list(self.keys),
            "sent": self.sent,
            # Kept explicitly False: sending a key is not proof of movement.
            "movement_verified": False,
            "note": self.note,
        }


class ControllerDiagnostics:
    """Non-blocking single-action / sequence diagnostics bound to a clock.

    Direction holds start on :meth:`perform` and release on :meth:`tick` once
    ``hold_ms`` elapsed.  :meth:`stop` releases the active key and calls
    ``controller.release_all()``.  Camera actions send arrow-key taps.
    """

    def __init__(
        self,
        controller: Controller,
        *,
        clock: Callable[[], float] = time.monotonic,
        hold_ms: int = 300,
        direction_keys: dict[str, str] | None = None,
        camera_keys: dict[str, str] | None = None,
    ) -> None:
        if int(hold_ms) < 0:
            raise ValueError("hold_ms must be non-negative")
        self.controller = controller
        self.clock = clock
        self.hold_ms = int(hold_ms)
        self.direction_keys = dict(direction_keys or DIRECTION_KEYS)
        self.camera_keys = dict(camera_keys or CAMERA_KEYS)
        self._active_key: str | None = None
        self._active_action: str | None = None
        self._active_until: float | None = None
        self._queue: deque[str] = deque()
        self._results: list[DiagnosticResult] = []

    # ------------------------------------------------------------------ properties
    @property
    def active_key(self) -> str | None:
        return self._active_key

    @property
    def active_action(self) -> str | None:
        return self._active_action

    @property
    def is_active(self) -> bool:
        return self._active_key is not None or bool(self._queue)

    @property
    def results(self) -> list[DiagnosticResult]:
        return list(self._results)

    # ------------------------------------------------------------------ internal
    def _record(
        self,
        action: str,
        phase: str,
        *,
        keys: Iterable[str] = (),
        sent: bool = False,
        note: str = "",
    ) -> DiagnosticResult:
        result = DiagnosticResult(
            action=action,
            phase=phase,
            keys=tuple(keys),
            sent=bool(sent),
            movement_verified=False,  # never claim unverified movement
            note=note,
        )
        self._results.append(result)
        return result

    def _start_hold(self, action: str) -> DiagnosticResult:
        key = self.direction_keys[action]
        try:
            self.controller.key_down(key)
        except ControllerError:
            self._safe_release_all()
            raise
        self._active_key = key
        self._active_action = action
        self._active_until = float(self.clock()) + self.hold_ms / 1000.0
        return self._record(
            action,
            "started",
            keys=(key,),
            sent=True,
            note="direction_hold_started_unverified",
        )

    def _start_camera(self, action: str) -> DiagnosticResult:
        key = self.camera_keys[action]
        try:
            self.controller.tap_key(key)
        except ControllerError:
            self._safe_release_all()
            raise
        return self._record(
            action,
            "completed",
            keys=(key,),
            sent=True,
            note="camera_command_sent_unverified",
        )

    def _start_next(self) -> DiagnosticResult | None:
        while self._queue:
            action = self._queue.popleft()
            if action in self.direction_keys:
                return self._start_hold(action)
            if action in self.camera_keys:
                return self._start_camera(action)
            if action == "stop":
                return self.stop()
            # Unknown queued action: record an error instead of silently ignoring.
            return self._record(action, "error", note="unsupported_diagnostic_action")
        return None

    def _release_active(self, *, phase: str = "completed", note: str = "direction_hold_released_unverified") -> DiagnosticResult | None:
        action = self._active_action
        key = self._active_key
        if action is None or key is None:
            self._active_key = None
            self._active_action = None
            self._active_until = None
            return None
        self._active_key = None
        self._active_action = None
        self._active_until = None
        try:
            self.controller.key_up(key)
        except ControllerError:
            self._safe_release_all()
            self._record(action, "error", keys=(key,), sent=False, note="direction_release_failed")
            raise
        return self._record(action, phase, keys=(key,), sent=False, note=note)

    def _safe_release_all(self) -> None:
        try:
            self.controller.release_all()
        except Exception:
            pass

    # ------------------------------------------------------------------ public API
    def perform(self, action: str, *, sequence: Sequence[str] | None = None) -> DiagnosticResult | None:
        """Start one diagnostic action (or a sequence of actions)."""
        if action not in DIAGNOSTIC_ACTIONS:
            raise ValueError(
                f"unknown diagnostic action '{action}'; supported: {', '.join(DIAGNOSTIC_ACTIONS)}"
            )
        if self._active_key is not None:
            self._release_active(phase="completed", note="replaced_by_next_action")
        if self._queue:
            self._queue.clear()
        if action == "stop":
            return self.stop()
        if action == "sequence":
            actions = list(sequence) if sequence is not None else ["forward", "back", "left", "right"]
            if not actions:
                return None
            for item in actions:
                if item not in DIAGNOSTIC_ACTIONS or item == "sequence":
                    raise ValueError(f"unsupported sequence action: {item}")
            self._queue.extend(actions)
            return self._start_next()
        if action in self.direction_keys:
            return self._start_hold(action)
        return self._start_camera(action)

    def tick(self, now: float | None = None) -> list[DiagnosticResult]:
        """Advance active holds and return all diagnostic results created."""
        start_index = len(self._results)
        now = float(self.clock() if now is None else now)
        while True:
            if self._active_key is not None:
                if self._active_until is not None and now + 1e-9 < self._active_until:
                    break
                self._release_active()
                # After releasing, a queued next action may start immediately.
            next_result = self._start_next() if self._active_key is None else None
            if next_result is None:
                break
        return self._results[start_index:]

    def stop(self) -> DiagnosticResult:
        """Release the active key, clear the queue and release all held keys."""
        action = self._active_action or "stop"
        keys = (self._active_key,) if self._active_key is not None else ()
        self._queue.clear()
        self._active_key = None
        self._active_action = None
        self._active_until = None
        try:
            self.controller.release_all()
        except ControllerError:
            self._record(action, "error", keys=keys, sent=False, note="release_all_failed")
            raise
        return self._record(
            action,
            "stopped",
            keys=keys,
            sent=False,
            note="stop_release_all_unverified",
        )

    def close(self) -> None:
        try:
            self.stop()
        except Exception:
            pass


__all__ = ["ControllerDiagnostics", "DIAGNOSTIC_ACTIONS", "DiagnosticResult"]
