"""Controller wrapper that logs every command, hold duration and result."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .base import Controller, ControllerError


@dataclass(frozen=True)
class ControllerCommand:
    action: str
    phase: str  # "sent" | "completed" | "error" | "release_all"
    key: str | None = None
    button: str | None = None
    x: float | None = None
    y: float | None = None
    duration_ms: float | None = None
    held_keys: tuple[str, ...] = ()
    detail: str = ""
    timestamp: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "action": self.action,
            "phase": self.phase,
            "held_keys": list(self.held_keys),
            "detail": self.detail,
            "timestamp": round(float(self.timestamp), 6),
        }
        if self.key is not None:
            data["key"] = self.key
        if self.button is not None:
            data["button"] = self.button
        if self.x is not None and self.y is not None:
            data["x"] = round(float(self.x), 2)
            data["y"] = round(float(self.y), 2)
        if self.duration_ms is not None:
            data["duration_ms"] = round(float(self.duration_ms), 3)
        return data


class InstrumentedController(Controller):
    """Delegates to a real/simulated controller and reports command results.

    Logging distinguishes the fact that a command was sent from any claimed
    game effect; movement verification lives in navigation/movement.py.
    """

    def __init__(
        self,
        inner: Controller,
        *,
        on_command: Callable[[ControllerCommand], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        perf_clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.inner = inner
        self.on_command = on_command
        self.clock = clock
        self._perf_clock = perf_clock
        self._lock = threading.RLock()
        self._held: dict[str, float] = {}
        self.command_count = 0

    @property
    def held_keys(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._held)

    def _emit(self, command: ControllerCommand) -> None:
        self.command_count += 1
        if self.on_command is not None:
            try:
                self.on_command(command)
            except Exception:
                pass

    def _duration_ms(self, started: float) -> float:
        return max(0.0, (self._perf_clock() - started) * 1000.0)

    # ------------------------------------------------------------------ Controller
    def cursor_position(self) -> tuple[float, float]:
        return self.inner.cursor_position()

    def move_mouse_to(self, x: float, y: float) -> None:
        started = self._perf_clock()
        try:
            self.inner.move_mouse_to(x, y)
        except Exception as exc:
            self._emit(self._command("move_mouse_to", "error", x=x, y=y, detail=str(exc), started=started))
            raise
        self._emit(self._command("move_mouse_to", "sent", x=x, y=y, started=started))

    def click(self, button: str = "left") -> None:
        started = self._perf_clock()
        try:
            self.inner.click(button)
        except Exception as exc:
            self._emit(self._command("click", "error", button=button, detail=str(exc), started=started))
            raise
        self._emit(self._command("click", "sent", button=button, started=started))

    def key_down(self, key: str) -> None:
        started = self._perf_clock()
        try:
            self.inner.key_down(key)
        except Exception as exc:
            self._emit(self._command("key_down", "error", key=key, detail=str(exc), started=started))
            raise
        with self._lock:
            self._held[str(key)] = started
            held = tuple(self._held)
        self._emit(self._command("key_down", "sent", key=key, held_keys=held, started=started))

    def key_up(self, key: str) -> None:
        started = self._perf_clock()
        with self._lock:
            down_started = self._held.pop(str(key), None)
        try:
            self.inner.key_up(key)
        except Exception as exc:
            self._emit(
                self._command(
                    "key_up",
                    "error",
                    key=key,
                    detail=str(exc),
                    started=down_started if down_started is not None else started,
                    held_keys=tuple(self._held),
                )
            )
            raise
        duration = self._duration_ms(down_started) if down_started is not None else max(0.0, self._duration_ms(started))
        self._emit(
            self._command(
                "key_up",
                "completed",
                key=key,
                duration_ms=duration,
                held_keys=tuple(self._held),
                started=started,
            )
        )

    def tap_key(self, key: str) -> None:
        started = self._perf_clock()
        try:
            self.inner.tap_key(key)
        except Exception as exc:
            self._emit(self._command("tap_key", "error", key=key, detail=str(exc), started=started))
            raise
        self._emit(
            self._command(
                "tap_key",
                "completed",
                key=key,
                duration_ms=self._duration_ms(started),
                started=started,
            )
        )

    def release_all(self) -> None:
        started = self._perf_clock()
        with self._lock:
            held_snapshot = dict(self._held)
            keys = tuple(held_snapshot)
        try:
            self.inner.release_all()
        except Exception as exc:
            # The inner controller clears/discards held keys even on partial error.
            with self._lock:
                for key in keys:
                    self._held.pop(key, None)
            self._emit(
                self._command(
                    "release_all",
                    "error",
                    detail=str(exc),
                    held_keys=keys,
                    started=started,
                )
            )
            raise
        with self._lock:
            for key in keys:
                self._held.pop(key, None)
        durations = {key: self._duration_ms(value) for key, value in held_snapshot.items()}
        detail = ""
        if durations:
            detail = ", ".join(f"{key}={value:.1f}ms" for key, value in sorted(durations.items()))
        command = self._command("release_all", "release_all", held_keys=keys, detail=detail, started=started)
        self._emit(command)

    def close(self) -> None:
        try:
            self.inner.close()
        finally:
            with self._lock:
                self._held.clear()

    # ------------------------------------------------------------------ helpers
    def _command(
        self,
        action: str,
        phase: str,
        *,
        key: str | None = None,
        button: str | None = None,
        x: float | None = None,
        y: float | None = None,
        duration_ms: float | None = None,
        held_keys: tuple[str, ...] = (),
        detail: str = "",
        started: float | None = None,
    ) -> ControllerCommand:
        computed_duration = duration_ms
        if computed_duration is None and started is not None and action in ("move_mouse_to", "click"):
            computed_duration = self._duration_ms(started)
        return ControllerCommand(
            action=action,
            phase=phase,
            key=key,
            button=button,
            x=x,
            y=y,
            duration_ms=computed_duration,
            held_keys=held_keys,
            detail=detail,
            timestamp=self.clock(),
        )


__all__ = ["ControllerCommand", "InstrumentedController"]
