"""Incremental, interruptible execution of navigation routes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from config.models import Route
from controller.base import Controller, ControllerError

from .errors import OrientationLostError


@dataclass(frozen=True)
class NavigationProgress:
    arrived: bool
    landmark_confirmed: bool
    steps_completed: int
    total_steps: int
    waiting_for_landmark: bool = False


class RouteNavigator:
    """Execute a route step-by-step without blocking the engine loop.

    The engine calls :meth:`tick` periodically with the current time and the
    set of visible landmark ids.  Timed steps (``hold``/``wait``) advance only
    when their duration has elapsed, which makes pause/stop immediate.
    """

    def __init__(
        self,
        controller: Controller,
        route: Route,
        *,
        start_delay_ms: int = 0,
    ) -> None:
        if start_delay_ms < 0:
            raise ValueError("start_delay_ms must not be negative")
        self.controller = controller
        self.route = route
        self.start_delay_s = float(start_delay_ms) / 1000.0
        self.timeout_s = float(route.arrival_timeout_ms) / 1000.0
        self._started_at: float | None = None
        self._step_index = 0
        self._step_started_at: float | None = None
        self._active_key: str | None = None
        self._suspended = False
        self._finished = False
        self._landmark_confirmed = False
        self._paused_at: float | None = None

    # ------------------------------------------------------------------ lifecycle
    def start(self, now: float) -> None:
        self._started_at = float(now)
        self._step_index = 0
        self._step_started_at = None
        self._active_key = None
        self._suspended = False
        self._finished = False
        self._landmark_confirmed = False
        self._paused_at = None

    def suspend(self, now: float | None = None) -> None:
        """Pause the route and release an actively held route key."""
        self._suspended = True
        self._paused_at = float(now) if now is not None else None
        self._step_started_at = None
        try:
            self._release_active_key()
        finally:
            self._active_key = None

    def resume(self, now: float | None = None) -> None:
        """Resume after pause; the current timed step restarts from zero."""
        if now is not None and self._paused_at is not None and self._started_at is not None:
            self._started_at += float(now) - self._paused_at
        self._paused_at = None
        self._suspended = False
        self._step_started_at = None

    def abort(self) -> None:
        self._suspended = True
        try:
            self._release_active_key()
        except ControllerError:
            pass
        finally:
            self._active_key = None
            self._paused_at = None

    # ------------------------------------------------------------------ progress
    @property
    def step_index(self) -> int:
        return self._step_index

    @property
    def active_key(self) -> str | None:
        return self._active_key

    @property
    def finished(self) -> bool:
        return self._finished

    def _release_active_key(self) -> None:
        key = self._active_key
        self._active_key = None
        if key is not None:
            self.controller.key_up(key)

    def _progress(
        self,
        *,
        arrived: bool = False,
        waiting: bool = False,
    ) -> NavigationProgress:
        return NavigationProgress(
            arrived=arrived,
            landmark_confirmed=self._landmark_confirmed,
            steps_completed=self._step_index,
            total_steps=len(self.route.steps),
            waiting_for_landmark=waiting,
        )

    # ------------------------------------------------------------------ execution
    def tick(self, now: float, landmarks: Iterable[str] = ()) -> NavigationProgress:
        if self._started_at is None:
            raise RuntimeError("RouteNavigator.start() must be called before tick()")
        if self._finished:
            return self._progress(arrived=True)
        if self._suspended:
            return self._progress(waiting=False)

        now = float(now)
        visible = set(landmarks)
        arrival_landmark = self.route.arrival_landmark

        # A visible arrival landmark is the strongest confirmation and can
        # stop the route early (also prevents walking past the field).
        if arrival_landmark is not None and arrival_landmark in visible:
            self._release_active_key()
            self._step_started_at = None
            self._finished = True
            self._landmark_confirmed = True
            return self._progress(arrived=True)

        if now - self._started_at + 1e-9 < self.start_delay_s:
            return self._progress(waiting=False)

        steps = self.route.steps
        while self._step_index < len(steps):
            step = steps[self._step_index]
            if step.action == "tap":
                assert step.key is not None
                self.controller.tap_key(step.key)
                self._step_index += 1
                continue
            if step.action == "click":
                self.controller.click(step.button)
                self._step_index += 1
                continue

            # Timed step: hold or wait
            if self._step_started_at is None:
                self._step_started_at = now
                if step.action == "hold":
                    assert step.key is not None
                    self.controller.key_down(step.key)
                    self._active_key = step.key

            duration_s = float(step.duration_ms) / 1000.0
            elapsed = now - self._step_started_at
            if elapsed + 1e-9 >= duration_s:
                key = self._active_key
                self._active_key = None
                self._step_started_at = None
                if step.action == "hold" and key is not None:
                    self.controller.key_up(key)
                self._step_index += 1
                continue
            break

        if self._step_index >= len(steps):
            if arrival_landmark is None:
                self._release_active_key()
                self._finished = True
                return self._progress(arrived=True)
            if now - self._started_at > self.timeout_s + 1e-9:
                raise OrientationLostError(
                    f"arrival landmark '{arrival_landmark}' was not detected within "
                    f"{self.route.arrival_timeout_ms} ms for route '{self.route.id}'"
                )
            return self._progress(waiting=True)

        if now - self._started_at > self.timeout_s + 1e-9:
            raise OrientationLostError(
                f"route '{self.route.id}' did not reach its destination within "
                f"{self.route.arrival_timeout_ms} ms"
            )
        return self._progress(waiting=False)


__all__ = ["NavigationProgress", "RouteNavigator"]
