"""Background worker that drives :class:`engine.engine.Engine` without blocking callers."""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any

from config.models import Profile

from .engine import Engine
from .events import EventKind
from .states import ACTIVE_STATES, SessionState

logger = logging.getLogger("phoenix.runner")


class EngineRunner:
    """Threaded command queue + periodic ``Engine.tick`` loop.

    Commands (start/pause/resume/stop/emergency_stop) are queued and executed
    on the worker thread.  The GUI/CLI caller never blocks on capture or
    computer vision, and engine events are delivered from the worker thread
    (Qt bridges use a queued signal connection).
    """

    def __init__(self, engine: Engine, *, tick_interval_s: float = 0.05) -> None:
        if tick_interval_s <= 0:
            raise ValueError("tick_interval_s must be positive")
        self.engine = engine
        self.tick_interval_s = float(tick_interval_s)
        self._commands: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._wake = threading.Event()
        self._shutdown = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_lock = threading.RLock()

    # ------------------------------------------------------------------ public API
    def start(self, profile: Profile | None = None, *, start_at_field: bool = False) -> None:
        self._submit("start", (profile, bool(start_at_field)) if start_at_field else profile)

    def pause(self) -> None:
        self._submit("pause", None)

    def resume(self) -> None:
        self._submit("resume", None)

    def stop(self) -> None:
        self._submit("stop", None)

    def emergency_stop(self, reason: str = "emergency_stop") -> None:
        self._submit("emergency_stop", reason)

    def submit(self, command: str, payload: Any = None) -> None:
        self._submit(command, payload)

    def shutdown(self, timeout: float = 3.0) -> None:
        """Stop any session, stop the worker thread and release adapters."""
        try:
            self._submit("stop", None)
        except Exception:
            pass
        with self._thread_lock:
            thread = self._thread
            self._shutdown.set()
            self._wake.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        for closer in (getattr(self.engine.controller, "close", None), getattr(self.engine.capture, "close", None)):
            if callable(closer):
                try:
                    closer()
                except Exception:
                    logger.exception("adapter close failed")

    def wait_for_state(self, state: SessionState, timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.engine.state == state:
                return True
            time.sleep(0.005)
        return self.engine.state == state

    @property
    def is_worker_alive(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    # ------------------------------------------------------------------ internals
    def _submit(self, command: str, payload: Any) -> None:
        if self._shutdown.is_set():
            raise RuntimeError("EngineRunner has been shut down")
        self._commands.put((command, payload))
        self._ensure_thread()
        self._wake.set()

    def _ensure_thread(self) -> None:
        with self._thread_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._loop,
                name="phoenix-engine-runner",
                daemon=True,
            )
            self._thread.start()

    def _process_commands(self) -> bool:
        """Return True when a shutdown-like command was processed."""
        while True:
            try:
                command, payload = self._commands.get_nowait()
            except queue.Empty:
                return False
            try:
                if command == "start":
                    if isinstance(payload, tuple) and len(payload) == 2 and isinstance(payload[1], bool):
                        self.engine.start(payload[0], start_at_field=payload[1])
                    else:
                        self.engine.start(payload)
                elif command == "pause":
                    self.engine.pause()
                elif command == "resume":
                    self.engine.resume()
                elif command == "stop":
                    self.engine.stop()
                elif command == "emergency_stop":
                    self.engine.emergency_stop(str(payload or "emergency_stop"))
                else:
                    raise ValueError(f"unknown runner command: {command}")
            except Exception as exc:
                logger.exception("runner command '%s' failed", command)
                try:
                    self.engine._emit(  # noqa: SLF001 - same package event bridge
                        EventKind.FAULT,
                        f"command '{command}' failed: {exc}",
                        {"fault": "command_error", "command": command, "error": str(exc)},
                    )
                except Exception:
                    logger.exception("failed to emit command error event")

    def _loop(self) -> None:
        while not self._shutdown.is_set():
            self._process_commands()
            if self._shutdown.is_set():
                break
            state = self.engine.state
            tick_started = time.monotonic()
            if state in ACTIVE_STATES or state == SessionState.PAUSED:
                try:
                    self.engine.tick()
                except Exception:
                    # Engine.tick is designed not to raise, but keep the worker alive.
                    logger.exception("unexpected exception leaked from Engine.tick")
            elapsed = time.monotonic() - tick_started
            # Fixed-rate scheduling without adding a full sleep after a slow CV tick.
            wait_s = max(0.0, self.tick_interval_s - elapsed)
            if wait_s > 0:
                self._wake.wait(wait_s)
            self._wake.clear()
        # Best effort cleanup if shutdown happened during a session.
        try:
            if self.engine.state not in (SessionState.IDLE, SessionState.STOPPED):
                self.engine.stop()
        except Exception:
            logger.exception("runner shutdown stop failed")


__all__ = ["EngineRunner"]
