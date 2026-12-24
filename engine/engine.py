"""Synchronous, deterministic session engine (state machine + module orchestration).

The engine coordinates capture -> vision -> gather/navigation -> controller.
It contains no GUI code and no blocking sleeps: :meth:`Engine.tick` advances the
session by one iteration, which makes unit tests deterministic.  Real-time
execution is provided by :class:`engine.runner.EngineRunner`.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable

from capture.errors import CaptureUnavailableError
from capture.focus import AlwaysFocusedMonitor, FocusMonitor
from capture.models import Frame
from capture.sources import CaptureSource
from config.catalog import Catalog
from config.models import (
    Profile,
    normalize_profile,
    validate_profile,
)
from controller.base import Controller, ControllerError
from controller.observed import ControllerCommand, InstrumentedController
from gather.mechanic import (
    CollectionMechanic,
    CollectActionResult,
    PointerClickMechanic,
    mechanic_from_name,
)
from gather.priorities import (
    Candidate,
    TargetSelector,
    anchor_cost,
    target_signature,
)
from gather.verifier import FrameChangeVerifier
from navigation import (
    CharacterMover,
    MovementCalibrationError,
    MovementNoProgressError,
    NavigationError,
    OrientationLostError,
    RouteNavigator,
    RouteUnavailableError,
    StuckError,
    TargetNavigator,
    select_route,
)
from telemetry.journal import EventJournal
from telemetry.stats import SessionStats
from vision.detectors import LandmarkDetectorProtocol, TokenDetector
from vision.metrics import VisionMetricsSnapshot, VisionMetricsTracker
from vision.models import Observation, VisionError

from .events import EngineEvent, EventKind, EventSink
from .states import (
    ACTIVE_STATES,
    InvalidTransitionError,
    SessionState,
    StateMachine,
)

logger = logging.getLogger("phoenix.engine")


@dataclass
class _FailureRecord:
    observation: Observation
    attempts: int = 0
    next_retry_at: float = 0.0
    last_seen_at: float = 0.0


class Engine:
    """Autonomous Bees Farm session engine.

    Parameters
    ----------
    catalog:
        Field and token catalog loaded from ``assets/`` and fields JSON.
    capture, controller, focus_monitor:
        Injected adapters; tests use in-memory implementations.
    detector / detector_factory:
        Either a ready token detector or a factory called with the validated
        profile at each session start (lets detection settings come from the
        profile).
    landmark_detector:
        Optional visual landmark detector used for arrival confirmation.
    """

    def __init__(
        self,
        *,
        catalog: Catalog,
        capture: CaptureSource,
        controller: Controller,
        detector: TokenDetector | None = None,
        detector_factory: Callable[[Profile], TokenDetector] | None = None,
        landmark_detector: LandmarkDetectorProtocol | None = None,
        focus_monitor: FocusMonitor | None = None,
        journal: EventJournal | None = None,
        stats: SessionStats | None = None,
        clock: Callable[[], float] = time.monotonic,
        default_profile: Profile | None = None,
        max_step_px: float = 240.0,
        tolerance_px: float = 12.0,
        match_radius_px: float = 64.0,
        focus_grace_s: float = 0.0,
        tick_interval_s: float | None = None,
        perf_clock: Callable[[], float] = time.perf_counter,
        vision_movement: bool = False,
        require_visual_arrival: bool = False,
        single_target: bool = False,
    ) -> None:
        if detector is None and detector_factory is None:
            raise ValueError("Engine requires either detector or detector_factory")
        if focus_grace_s < 0:
            raise ValueError("focus_grace_s must not be negative")
        if tick_interval_s is not None and tick_interval_s <= 0:
            raise ValueError("tick_interval_s must be positive or None")
        self.catalog = catalog
        self.capture = capture
        self.controller = controller
        self._vision_movement = bool(vision_movement)
        self._require_visual_arrival = bool(require_visual_arrival)
        self._single_target = bool(single_target)
        self._control = InstrumentedController(controller, on_command=self._on_controller_command)
        self._mover: CharacterMover | None = None
        self._detector_fixed = detector
        self._detector_factory = detector_factory
        self._detector: TokenDetector | None = detector
        self.landmark_detector = landmark_detector
        self.focus_monitor: FocusMonitor = focus_monitor or AlwaysFocusedMonitor()
        self.journal = journal
        self.stats = stats or SessionStats()
        self.clock = clock
        self._max_step_px = float(max_step_px)
        self._tolerance_px = float(tolerance_px)
        self._match_radius_px = float(match_radius_px)
        self._focus_grace_s = float(focus_grace_s)
        self._tick_interval_s = float(tick_interval_s) if tick_interval_s is not None else None
        self._perf_clock = perf_clock
        self._focus_grace_until = 0.0
        self._focus_ever_acquired = False
        self._focus_wait_reported = False

        self._lock = threading.RLock()
        self._listeners: list[EventSink] = []
        self._state_machine = StateMachine()
        self.default_profile = validate_profile(
            normalize_profile(default_profile or catalog.default_profile(), catalog), catalog
        )
        self.vision_metrics = VisionMetricsTracker(
            threshold=self.default_profile.confidence_threshold,
            template_count=len(catalog.token_order),
            clock=clock,
        )

        # Session state (reset on each start)
        self._active_profile: Profile = self.default_profile.copy()
        self._route: Route | None = None
        self._selector: TargetSelector | None = None
        self._verifier: FrameChangeVerifier | None = None
        self._nav_session: RouteNavigator | None = None
        self._target_navigator: TargetNavigator | None = None
        self.preview_snapshot = (None, [], [])
        self._last_frame: Frame | None = None
        self._last_observations: list[Observation] = []
        self._target: Candidate | None = None
        self._last_target_change_at = -math.inf
        self._targeting_started_at: float | None = None
        self._resume_state: SessionState | None = None
        self._paused_at: float | None = None
        self._phase_started_at: float | None = None
        self._before_frame: Frame | None = None
        self._before_target: Candidate | None = None
        self._verify_absent_frames = 0
        self._last_movement: object | None = None
        self._mechanic: CollectionMechanic = PointerClickMechanic()
        self._last_collect_action: CollectActionResult | None = None
        self._active_failure: _FailureRecord | None = None
        self._failure_records: list[_FailureRecord] = []

    # ------------------------------------------------------------------ events
    @property
    def state(self) -> SessionState:
        return self._state_machine.state

    @property
    def state_machine(self) -> StateMachine:
        return self._state_machine

    @property
    def profile(self) -> Profile:
        return self._active_profile.copy()

    @property
    def route(self) -> Route | None:
        return self._route

    @property
    def target(self) -> Candidate | None:
        return self._target

    @property
    def last_frame(self) -> Frame | None:
        return self._last_frame

    @property
    def last_observations(self) -> list[Observation]:
        return list(self._last_observations)

    def _on_controller_command(self, command: ControllerCommand) -> None:
        try:
            self.stats.increment("controller_commands")
            self._emit(
                EventKind.CONTROLLER_COMMAND,
                f"{command.action} {command.phase}" + (f" key={command.key}" if command.key else ""),
                command.to_dict(),
            )
        except Exception:
            logger.exception("failed to emit controller command event")

    def add_listener(self, listener: EventSink) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: EventSink) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _emit(
        self,
        kind: str,
        message: str = "",
        data: dict | None = None,
        *,
        now: float | None = None,
    ) -> EngineEvent:
        timestamp = float(now if now is not None else self.clock())
        event = EngineEvent(
            kind=kind,
            message=message,
            data=dict(data or {}),
            timestamp=timestamp,
            state=self._state_machine.state.value,
            wall_time=time.time(),
        )
        if self.journal is not None:
            try:
                self.journal.record(event)
            except Exception:  # journal failure must not break control flow
                logger.exception("failed to write journal record")
        if kind in (EventKind.FAULT, EventKind.ERROR):
            logger.error("[%s] %s %s", event.state, kind, message)
        elif kind in (
            EventKind.STATE_CHANGED,
            EventKind.COLLECT_CONFIRMED,
            EventKind.COLLECT_UNCONFIRMED,
            EventKind.STOPPED,
            EventKind.PAUSED,
            EventKind.RESUMED,
            EventKind.ROUTE_SELECTED,
            EventKind.MOVEMENT_COMMAND,
            EventKind.TARGET_REACHED,
            EventKind.COLLECT_ATTEMPT,
        ):
            logger.info("[%s] %s %s", event.state, kind, message)
        else:
            logger.debug("[%s] %s %s", event.state, kind, message)
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:
                logger.exception("engine event listener failed")
        return event

    def _transition(self, new_state: SessionState, reason: str, now: float) -> None:
        old_state = self._state_machine.state
        self._state_machine.transition(new_state, reason, now)
        self._emit(
            EventKind.STATE_CHANGED,
            f"{old_state.value} -> {new_state.value}: {reason}",
            {"from": old_state.value, "to": new_state.value, "reason": reason},
            now=now,
        )

    def _force_stop(self, reason: str, message: str, now: float, *, fault: str | None = None) -> None:
        old = self._state_machine.state
        try:
            self._state_machine.force_stop(reason, now)
        except Exception:  # pragma: no cover - force_stop itself is total
            logger.exception("force_stop failed")
        self._emit(
            EventKind.STATE_CHANGED,
            f"{old.value} -> {self._state_machine.state.value}: {reason} (forced)",
            {
                "from": old.value,
                "to": self._state_machine.state.value,
                "reason": reason,
                "forced": True,
            },
            now=now,
        )
        if fault is not None:
            self._emit(
                EventKind.FAULT,
                message,
                {"fault": fault, "reason": message, "recovering": False},
                now=now,
            )

    # ------------------------------------------------------------------ lifecycle
    def start(self, profile: Profile | None = None, *, start_at_field: bool = False) -> bool:
        """Validate the profile and begin a new session.

        ``start_at_field=True`` enters FARMING directly with no navigation keys
        (a test mode for collecting on the current field).  Real/vision modes
        require a visually confirmed route arrival; completing a key sequence
        without a calibrated arrival landmark is never reported as arrival.
        """
        with self._lock:
            incoming = profile if profile is not None else self.default_profile
            normalized = validate_profile(normalize_profile(incoming, self.catalog), self.catalog)
            if self._state_machine.state not in (SessionState.IDLE, SessionState.STOPPED):
                raise InvalidTransitionError(
                    f"cannot start a session in state {self._state_machine.state.value}"
                )
            now = float(self.clock())
            self.stats.reset()
            self._active_profile = normalized
            try:
                self._mechanic = mechanic_from_name(normalized.collection_mechanic)
            except ValueError as exc:
                return self._fail_start("invalid_profile", str(exc), now)
            self.vision_metrics.configure(
                threshold=normalized.confidence_threshold,
                template_count=len(self.catalog.token_order),
            )
            self.vision_metrics.reset()

            field = self.catalog.field(normalized.field_id)
            route: Route | None = None
            if not start_at_field:
                try:
                    route = select_route(field, normalized.cannon_enabled)
                except RouteUnavailableError as exc:
                    self._route = None
                    return self._fail_start("route_unavailable", str(exc), now)
                if self._require_visual_arrival and route.arrival_landmark is None:
                    self._route = None
                    self.stats.increment("route_unverified")
                    return self._fail_start(
                        "route_unverified",
                        f"route '{route.id}' has no calibrated arrival_landmark; "
                        "key-sequence completion is not treated as arrival",
                        now,
                    )
            self._route = route

            try:
                detector = self._build_detector(normalized)
            except Exception as exc:
                self._route = None
                return self._fail_start("vision_error", f"cannot initialise detector: {exc}", now)
            self._detector = detector

            self._selector = TargetSelector(
                normalized.tokens,
                confidence_threshold=normalized.confidence_threshold,
                stale_after_ms=normalized.stale_after_ms,
                switch_margin=normalized.switch_margin,
                min_switch_interval_ms=normalized.min_switch_interval_ms,
                match_radius_px=self._match_radius_px,
            )
            self._verifier = FrameChangeVerifier(normalized.verify_min_scene_change)
            self._target_navigator = TargetNavigator(
                self._control,
                max_step_px=self._max_step_px,
                tolerance_px=self._tolerance_px,
            )
            self._mover = (
                CharacterMover(self._control, normalized.movement)
                if self._vision_movement
                else None
            )
            self._nav_session = RouteNavigator(self._control, route) if route is not None else None
            if self._nav_session is not None:
                self._nav_session.start(now)
            self._reset_session_fields()
            if self._mover is not None:
                self._mover.reset()
            self._focus_grace_until = now + self._focus_grace_s
            self._focus_ever_acquired = False
            self._focus_wait_reported = False
            self.preview_snapshot = (None, [], [])
            self._last_frame = None
            self._last_observations = []
            self._last_target_change_at = -math.inf

            if route is None:
                # Test mode: gather on the current field without navigation keys.
                self._transition(SessionState.NAVIGATING, "start_at_field", now)
                self._transition(SessionState.FARMING, "start_at_field", now)
                self.stats.increment("field_sessions")
                self._emit(
                    EventKind.FIELD_SESSION_STARTED,
                    f"started gathering on current field '{field.id}' without navigation",
                    {
                        "field_id": field.id,
                        "field_name": field.name,
                        "navigation_skipped": True,
                        "start_at_field": True,
                    },
                    now=now,
                )
                return True

            self._transition(SessionState.NAVIGATING, "session_start", now)
            self.stats.increment("navigation_started")
            self._emit(
                EventKind.ROUTE_SELECTED,
                f"field={normalized.field_id} route={route.id} method={route.method}",
                {
                    "field_id": normalized.field_id,
                    "field_name": field.name,
                    "route_id": route.id,
                    "route_method": route.method,
                    "cannon_enabled": normalized.cannon_enabled,
                    "route": route.to_dict(),
                    "arrival_landmark": route.arrival_landmark,
                },
                now=now,
            )
            self._emit(
                EventKind.NAVIGATION_STARTED,
                f"navigating via '{route.id}'",
                {"route_id": route.id, "method": route.method},
                now=now,
            )
            return True

    def _build_detector(self, profile: Profile) -> TokenDetector:
        if self._detector_factory is not None:
            return self._detector_factory(profile)
        if self._detector_fixed is not None:
            return self._detector_fixed
        raise VisionError("no token detector configured")

    def _reset_session_fields(self) -> None:
        self._target = None
        self._targeting_started_at = None
        self._resume_state = None
        self._paused_at = None
        self._phase_started_at = None
        self._before_frame = None
        self._before_target = None
        self._verify_absent_frames = 0
        self._last_collect_action = None
        self._active_failure = None
        self._failure_records.clear()

    def _fail_start(self, kind: str, message: str, now: float) -> bool:
        self.stats.increment("errors")
        self._release_inputs()
        if self._state_machine.state == SessionState.IDLE:
            try:
                self._transition(SessionState.STOPPED, kind, now)
            except Exception:
                self._force_stop(kind, message, now)
        self._emit(
            EventKind.FAULT,
            message,
            {"fault": kind, "reason": message, "recovering": False},
            now=now,
        )
        self._reset_session_fields()
        self._nav_session = None
        self._target_navigator = None
        return False

    def pause(self) -> bool:
        with self._lock:
            state = self._state_machine.state
            if state not in ACTIVE_STATES:
                return False
            now = float(self.clock())
            release_errors: list[str] = []
            if state == SessionState.NAVIGATING and self._nav_session is not None:
                try:
                    self._nav_session.suspend(now)
                except Exception as exc:
                    release_errors.append(f"route suspend: {exc}")
            if self._mover is not None:
                try:
                    self._mover.abort()
                except Exception as exc:
                    release_errors.append(f"mover abort: {exc}")
            try:
                self._control.release_all()
            except Exception as exc:
                release_errors.append(f"controller release_all: {exc}")
            if release_errors:
                self._fault("input_error", "pause release failed: " + "; ".join(release_errors), now)
                return False
            self._resume_state = state
            self._paused_at = now
            try:
                self._transition(SessionState.PAUSED, "user_pause", now)
            except Exception as exc:
                self._fault("invalid_transition", f"cannot enter PAUSED: {exc}", now)
                return False
            self.stats.increment("pauses")
            self._emit(EventKind.PAUSED, "session paused", {"paused_from": state.value}, now=now)
            return True

    def resume(self) -> bool:
        with self._lock:
            if self._state_machine.state != SessionState.PAUSED:
                return False
            now = float(self.clock())
            resume_state = self._resume_state
            if resume_state not in ACTIVE_STATES:
                self._fault("invalid_transition", "paused session has no valid active state", now)
                return False
            try:
                focused = bool(self.focus_monitor.has_focus())
            except Exception as exc:
                self._fault("focus_lost", f"focus check failed while paused: {exc}", now)
                return False
            if not focused:
                self._fault(
                    "focus_lost",
                    f"focus lost while paused ({self.focus_monitor.describe()})",
                    now,
                )
                return False
            try:
                available = bool(self.capture.is_available())
            except Exception:
                available = False
            if not available:
                self._fault("capture_unavailable", "capture unavailable while paused", now)
                return False

            paused_for = (now - self._paused_at) if self._paused_at is not None else 0.0
            try:
                if resume_state == SessionState.NAVIGATING and self._nav_session is not None:
                    self._nav_session.resume(now)
                elif resume_state == SessionState.TARGETING and self._targeting_started_at is not None:
                    self._targeting_started_at += max(0.0, paused_for)
                    if self._mover is not None:
                        self._mover.reset()
                elif resume_state == SessionState.COLLECTING:
                    # The click was already sent; restart only the observation delay.
                    self._phase_started_at = now
            except Exception as exc:
                self._fault("internal_error", f"resume preparation failed: {exc}", now)
                return False
            try:
                self._transition(resume_state, "user_resume", now)
            except Exception as exc:
                self._fault("invalid_transition", f"cannot resume into {resume_state.value}: {exc}", now)
                return False
            self._resume_state = None
            self._paused_at = None
            self._emit(EventKind.RESUMED, "session resumed", {"resumed_to": resume_state.value}, now=now)
            return True

    def stop(self) -> bool:
        with self._lock:
            state = self._state_machine.state
            if state in (SessionState.IDLE, SessionState.STOPPED):
                self._release_inputs()
                return False
            now = float(self.clock())
            self._release_inputs()
            try:
                if self._state_machine.can_transition(SessionState.STOPPED):
                    self._transition(SessionState.STOPPED, "user_stop", now)
                else:
                    self._force_stop("user_stop", "stop forced from state " + state.value, now)
            except Exception as exc:
                self._force_stop("user_stop", f"stop failed: {exc}", now)
            self._reset_session_fields()
            self._nav_session = None
            self._emit(EventKind.STOPPED, "session stopped", {"emergency": False}, now=now)
            return True

    def emergency_stop(self, reason: str = "emergency_stop") -> bool:
        with self._lock:
            now = float(self.clock())
            state = self._state_machine.state
            release_errors = self._release_inputs()
            if state in (SessionState.IDLE, SessionState.STOPPED):
                return False
            self.stats.increment("emergency_stops")
            try:
                if self._state_machine.can_transition(SessionState.STOPPED):
                    self._transition(SessionState.STOPPED, reason, now)
                else:
                    self._force_stop(reason, "emergency stop forced from " + state.value, now)
            except Exception as exc:  # pragma: no cover - defensive safety path
                self._force_stop(reason, f"emergency stop failure: {exc}", now, fault="emergency_stop")
            self._reset_session_fields()
            self._nav_session = None
            self._emit(
                EventKind.STOPPED,
                "emergency stop",
                {"emergency": True, "reason": reason, "release_errors": release_errors},
                now=now,
            )
            return True

    # ------------------------------------------------------------------ input helpers
    def _release_inputs(self) -> list[str]:
        errors: list[str] = []
        if self._nav_session is not None:
            try:
                self._nav_session.abort()
            except Exception as exc:
                errors.append(f"route abort: {exc}")
        if self._mover is not None:
            try:
                self._mover.abort()
            except Exception as exc:
                errors.append(f"mover abort: {exc}")
        try:
            self._control.release_all()
        except Exception as exc:
            errors.append(f"release_all: {exc}")
        if errors:
            logger.warning("input release errors: %s", "; ".join(errors))
        return errors

    def _fault(self, kind: str, message: str, now: float | None = None) -> None:
        """Handle any fault: release inputs, mark RECOVERING, then STOP safely."""
        now = float(self.clock() if now is None else now)
        state = self._state_machine.state
        release_errors = self._release_inputs()
        self.stats.increment("errors")
        logger.error("fault [%s] in state %s: %s", kind, state.value, message)
        payload = {
            "fault": kind,
            "reason": message,
            "release_errors": release_errors,
        }
        try:
            if state in ACTIVE_STATES or state == SessionState.PAUSED:
                self._transition(SessionState.RECOVERING, kind, now)
                self.stats.increment("recoveries")
                self._emit(EventKind.FAULT, message, {**payload, "recovering": True}, now=now)
                self._transition(SessionState.STOPPED, kind, now)
            elif state == SessionState.IDLE:
                self._transition(SessionState.STOPPED, kind, now)
                self._emit(EventKind.FAULT, message, {**payload, "recovering": False}, now=now)
            elif state == SessionState.RECOVERING:
                self._emit(EventKind.FAULT, message, {**payload, "recovering": True}, now=now)
                self._transition(SessionState.STOPPED, kind, now)
            else:
                self._emit(EventKind.FAULT, message, {**payload, "recovering": False}, now=now)
        except Exception as exc:
            logger.exception("fault recovery path failed: %s", exc)
            try:
                self._force_stop(kind, message, now, fault=kind)
            except Exception:  # pragma: no cover
                logger.exception("force stop path failed")
        finally:
            self._reset_session_fields()
            self._nav_session = None

    # ------------------------------------------------------------------ tick
    def tick(self) -> None:
        """Advance the session by one non-blocking iteration."""
        with self._lock:
            state = self._state_machine.state
            if state in (SessionState.IDLE, SessionState.STOPPED, SessionState.RECOVERING):
                return
            tick_started = float(self.clock())
            now = tick_started
            try:
                try:
                    focused = bool(self.focus_monitor.has_focus())
                except Exception as exc:
                    self._fault("focus_lost", f"focus monitor error: {exc}", now)
                    return
                if not focused:
                    if state == SessionState.PAUSED:
                        self._fault(
                            "focus_lost",
                            f"game window lost focus ({self.focus_monitor.describe()})",
                            now,
                        )
                        return
                    # Startup grace: allow the user to switch from the terminal/GUI
                    # to the game window before focus is required.  No capture or
                    # input happens while waiting, so this is safe.
                    grace_active = (
                        not self._focus_ever_acquired
                        and self._focus_grace_s > 0
                        and now + 1e-9 < self._focus_grace_until
                    )
                    if grace_active:
                        if not self._focus_wait_reported:
                            self._focus_wait_reported = True
                            remaining_ms = max(0, int(round((self._focus_grace_until - now) * 1000)))
                            self._emit(
                                EventKind.WAITING_FOR_FOCUS,
                                f"waiting for game window focus (up to {remaining_ms} ms): "
                                f"{self.focus_monitor.describe()}",
                                {
                                    "grace_ms": int(round(self._focus_grace_s * 1000)),
                                    "monitor": self.focus_monitor.describe(),
                                },
                                now=now,
                            )
                        return
                    self._fault(
                        "focus_lost",
                        f"game window lost focus ({self.focus_monitor.describe()})",
                        now,
                    )
                    return
                if not self._focus_ever_acquired:
                    self._focus_ever_acquired = True
                    if self._focus_wait_reported:
                        self._emit(
                            EventKind.FOCUS_ACQUIRED,
                            "game window focus acquired",
                            {"monitor": self.focus_monitor.describe()},
                            now=now,
                        )
                if state == SessionState.PAUSED:
                    return

                capture_started = self._perf_clock()
                frame_timestamp = float(self.clock())
                try:
                    available = bool(self.capture.is_available())
                except Exception as exc:
                    raise CaptureUnavailableError(f"capture availability check failed: {exc}") from exc
                if not available:
                    raise CaptureUnavailableError("capture source is unavailable")
                frame = self.capture.grab()
                if not isinstance(frame, Frame):
                    raise CaptureUnavailableError("capture returned an invalid frame")
                capture_s = self._perf_clock() - capture_started
                frame.timestamp = frame_timestamp
                self._last_frame = frame
                self.stats.increment("frames_processed")

                vision_started = self._perf_clock()
                landmarks: set[str] = set()
                if state == SessionState.NAVIGATING:
                    landmarks = self._detect_landmarks(frame)
                observations: list[Observation] = []
                if state in (SessionState.FARMING, SessionState.TARGETING, SessionState.VERIFYING):
                    observations = self._detect_tokens(frame)
                elif state == SessionState.COLLECTING:
                    # Keep the last detections for a stable GUI preview while
                    # the collection action delay is being awaited.
                    observations = self._last_observations
                process_s = self._perf_clock() - vision_started
                completed_at = float(self.clock())
                latency_ms = max(0.0, (completed_at - tick_started) * 1000.0)
                if self._selector is not None:
                    self._selector.set_processing_latency_ms(latency_ms)
                self.vision_metrics.record(
                    capture_s=capture_s,
                    process_s=process_s,
                    resolution=(frame.width, frame.height),
                    detected_count=len(observations),
                    now=completed_at,
                    interval_s=self._tick_interval_s,
                )
                self._last_observations = observations
                # Publish a single frame and its own detections to Qt.
                detected = state in (SessionState.FARMING, SessionState.TARGETING, SessionState.VERIFYING)
                lost = list(getattr(self._detector, "lost_observations", ()) or []) if detected else []
                self.preview_snapshot = (frame, list(observations) if detected else [], lost)
                now = completed_at

                if state == SessionState.NAVIGATING:
                    self._tick_navigating(now, landmarks)
                elif state == SessionState.FARMING:
                    self._tick_farming(now, frame, observations)
                elif state == SessionState.TARGETING:
                    self._tick_targeting(now, frame, observations)
                elif state == SessionState.COLLECTING:
                    self._tick_collecting(now)
                elif state == SessionState.VERIFYING:
                    self._tick_verifying(now, frame, observations)
                else:
                    raise InvalidTransitionError(f"unknown or unsupported state: {state!r}")
            except (
                CaptureUnavailableError,
                ControllerError,
                OrientationLostError,
                StuckError,
                RouteUnavailableError,
                VisionError,
                InvalidTransitionError,
                NavigationError,
            ) as exc:
                kind = self._fault_kind(exc)
                self._fault(kind, str(exc), now)
            except Exception as exc:
                self._fault("internal_error", f"{type(exc).__name__}: {exc}", now)

    @staticmethod
    def _fault_kind(exc: Exception) -> str:
        if isinstance(exc, CaptureUnavailableError):
            return "capture_unavailable"
        if isinstance(exc, ControllerError):
            return "input_error"
        if isinstance(exc, OrientationLostError):
            return "orientation_lost"
        if isinstance(exc, MovementCalibrationError):
            return "movement_uncalibrated"
        if isinstance(exc, MovementNoProgressError):
            return "movement_stuck"
        if isinstance(exc, StuckError):
            return "stuck"
        if isinstance(exc, RouteUnavailableError):
            return "route_unavailable"
        if isinstance(exc, VisionError):
            return "vision_error"
        if isinstance(exc, InvalidTransitionError):
            return "invalid_transition"
        if isinstance(exc, NavigationError):
            return "navigation_error"
        return "internal_error"

    # ------------------------------------------------------------------ vision helpers
    def _detect_landmarks(self, frame: Frame) -> set[str]:
        if self.landmark_detector is None:
            return set()
        try:
            matches = self.landmark_detector.detect(frame)
        except VisionError:
            raise
        except Exception as exc:
            raise VisionError(f"landmark detector failed: {exc}") from exc
        return {match.landmark_id for match in matches}

    def _detect_tokens(self, frame: Frame) -> list[Observation]:
        detector = self._detector
        if detector is None:
            raise VisionError("token detector is not configured")
        try:
            raw = detector.detect(frame)
        except VisionError:
            raise
        except Exception as exc:
            raise VisionError(f"token detector failed: {exc}") from exc
        observations: list[Observation] = []
        for item in raw:
            if not isinstance(item, Observation):
                raise VisionError("token detector returned a non-Observation item")
            observations.append(item)
        observations.sort(key=lambda o: (-o.confidence, o.token_type, o.bbox))
        # Publish before emitting so GUI listeners reading last_observations see
        # the same observations as the event payload.
        self._last_observations = list(observations)
        if observations:
            self.stats.increment("observations_detected", len(observations))
            self._emit(
                EventKind.TARGETS_OBSERVED,
                f"detected {len(observations)} object(s)",
                {"count": len(observations), "observations": [o.to_dict() for o in observations]},
            )
        return observations

    # ------------------------------------------------------------------ navigation tick
    def _tick_navigating(self, now: float, landmarks: set[str]) -> None:
        session = self._nav_session
        if session is None:
            raise InvalidTransitionError("NAVIGATING without a navigation session")
        progress = session.tick(now, landmarks)
        if not progress.arrived:
            return
        self._nav_session = None
        self.stats.increment("navigation_completed")
        self._emit(
            EventKind.NAVIGATION_ARRIVED,
            "arrived at field"
            + (" (landmark confirmed)" if progress.landmark_confirmed else " (route finished)"),
            {
                "route_id": session.route.id,
                "method": session.route.method,
                "landmark_confirmed": progress.landmark_confirmed,
                "steps_completed": progress.steps_completed,
                "total_steps": progress.total_steps,
            },
            now=now,
        )
        self._transition(SessionState.FARMING, "arrived", now)

    # ------------------------------------------------------------------ gather tick
    def _cost_fn(self, frame: Frame) -> Callable[[Observation], float]:
        return anchor_cost(frame.width / 2.0, frame.height / 2.0)

    def _find_failure(self, observation: Observation) -> _FailureRecord | None:
        cx, cy = observation.center
        best: _FailureRecord | None = None
        best_distance = math.inf
        for record in self._failure_records:
            if record.observation.token_type != observation.token_type:
                continue
            rx, ry = record.observation.center
            distance = math.hypot(cx - rx, cy - ry)
            if distance <= self._match_radius_px and distance < best_distance:
                best = record
                best_distance = distance
        return best

    def _update_failure_presence(self, observations: list[Observation], now: float) -> None:
        if not self._failure_records:
            return
        stale_s = self._active_profile.stale_after_ms / 1000.0
        kept: list[_FailureRecord] = []
        for record in self._failure_records:
            seen = self._find_failure_in(record, observations)
            if seen is not None:
                record.observation = seen
                record.last_seen_at = now
                kept.append(record)
            elif now - record.last_seen_at <= stale_s + 1e-9:
                kept.append(record)
        self._failure_records = kept

    def _find_failure_in(self, record: _FailureRecord, observations: Iterable[Observation]) -> Observation | None:
        rx, ry = record.observation.center
        best: Observation | None = None
        best_distance = math.inf
        for observation in observations:
            if observation.token_type != record.observation.token_type:
                continue
            ox, oy = observation.center
            distance = math.hypot(ox - rx, oy - ry)
            if distance <= self._match_radius_px and distance < best_distance:
                best = observation
                best_distance = distance
        return best

    def _is_candidate_excluded(self, candidate: Candidate, now: float) -> bool:
        record = self._find_failure(candidate.observation)
        if record is None:
            return False
        if record.attempts >= self._active_profile.max_collect_attempts:
            return True
        return now < record.next_retry_at - 1e-9

    def _tick_farming(self, now: float, frame: Frame, observations: list[Observation]) -> None:
        selector = self._selector
        if selector is None:
            raise InvalidTransitionError("FARMING without target selector")
        self._update_failure_presence(observations, now)
        selection = selector.select(
            observations,
            now,
            self._cost_fn(frame),
            current=None,
            last_switch_at=None,
            exclude_fn=lambda candidate: self._is_candidate_excluded(candidate, now),
        )
        target = selection.target
        if target is None:
            self._target = None
            return
        self._target = target
        self._last_target_change_at = now
        self._targeting_started_at = now
        if self._mover is not None:
            self._mover.reset()
        self.stats.increment("targets_selected")
        self._emit(
            EventKind.TARGET_SELECTED,
            f"selected {target.token_type} priority={target.priority}",
            {"target": target.to_dict(), "reason": selection.reason, "eligible": selection.eligible_count},
            now=now,
        )
        self._transition(SessionState.TARGETING, "target_acquired", now)

    def _tick_targeting(self, now: float, frame: Frame, observations: list[Observation]) -> None:
        selector = self._selector
        if selector is None:
            raise InvalidTransitionError("TARGETING without target selector")
        target_navigator = self._target_navigator
        if target_navigator is None:
            raise InvalidTransitionError("TARGETING without navigation helper")
        self._update_failure_presence(observations, now)

        previous = self._target
        selection = selector.select(
            observations,
            now,
            self._cost_fn(frame),
            current=previous,
            last_switch_at=self._last_target_change_at,
            exclude_fn=lambda candidate: self._is_candidate_excluded(candidate, now),
        )
        if selection.target is None:
            if self._mover is not None:
                self._mover.abort()
            self._emit(
                EventKind.TARGET_LOST,
                "target no longer visible or eligible",
                {"last_target": previous.to_dict() if previous is not None else None},
                now=now,
            )
            self._target = None
            self._transition(SessionState.FARMING, "target_lost", now)
            return

        if selection.switched:
            if self._mover is not None:
                self._mover.abort()
                self._mover.reset()
            self.stats.increment("target_switches")
            self._emit(
                EventKind.TARGET_SWITCHED,
                f"switched target to {selection.target.token_type}: {selection.reason}",
                {
                    "from": previous.to_dict() if previous is not None else None,
                    "to": selection.target.to_dict(),
                    "reason": selection.reason,
                },
                now=now,
            )
            self._target = selection.target
            self._last_target_change_at = now
            self._targeting_started_at = now
        else:
            # Keep the refreshed observation (updated coordinates/confidence).
            self._target = selection.target
            if self._targeting_started_at is None:
                self._targeting_started_at = now
            if not self._vision_movement:
                timeout_s = self._active_profile.targeting_timeout_ms / 1000.0
                if now - self._targeting_started_at > timeout_s + 1e-9:
                    raise StuckError(
                        f"could not approach target '{self._target.token_type}' within "
                        f"{self._active_profile.targeting_timeout_ms} ms"
                    )

        target = self._target
        if target is None:  # defensive; selection.target was not None
            return

        if self._vision_movement:
            self._tick_vision_movement(now, frame, target)
            return

        obs = target.observation
        screen_x = frame.origin_x + obs.center[0]
        screen_y = frame.origin_y + obs.center[1]
        reached = target_navigator.step_towards(screen_x, screen_y)
        if reached:
            self._begin_collecting(now, frame, target)

    def _tick_vision_movement(self, now: float, frame: Frame, target: Candidate) -> None:
        mover = self._mover
        if mover is None:
            raise InvalidTransitionError("vision movement enabled without CharacterMover")
        movement = mover.tick(now, frame, target)
        self._last_movement = movement
        if movement.progress is not None:
            if movement.progress:
                self.stats.increment("movement_progress")
            else:
                self.stats.increment("movement_no_progress")
            self._emit(
                EventKind.MOVEMENT_PROGRESS if movement.progress else EventKind.MOVEMENT_NO_PROGRESS,
                f"movement progress={movement.progress}: {movement.reason} (distance={movement.distance})",
                {"target": target.to_dict(), "movement": movement.to_dict()},
                now=now,
            )
        if movement.command_sent:
            self.stats.increment("movement_pulses")
            self._emit(
                EventKind.MOVEMENT_COMMAND,
                f"movement command {','.join(movement.keys)} sent (movement not yet verified)",
                {
                    "target": target.to_dict(),
                    "movement": movement.to_dict(),
                    "keys": list(movement.keys),
                    "pulse_ms": self._active_profile.movement.pulse_ms,
                    "command_sent": True,
                    "movement_verified": False,
                },
                now=now,
            )
        if movement.arrived:
            self.stats.increment("targets_reached")
            self._emit(
                EventKind.TARGET_REACHED,
                f"target reached by vision-confirmed approach ({movement.reason})",
                {
                    "target": target.to_dict(),
                    "movement": movement.to_dict(),
                    "approach_confirmed": True,
                },
                now=now,
            )
            self._begin_collecting(now, frame, target)

    def _begin_collecting(self, now: float, frame: Frame, target: Candidate) -> None:
        record = self._find_failure(target.observation)
        if record is None:
            record = _FailureRecord(
                observation=target.observation,
                attempts=0,
                next_retry_at=0.0,
                last_seen_at=now,
            )
            self._failure_records.append(record)
        record.observation = target.observation
        record.last_seen_at = now
        record.attempts += 1
        self._active_failure = record
        self._before_frame = frame
        # Preserve the full Candidate (priority/cost) so later confirmed /
        # unconfirmed events never lose the priority of the selected target.
        self._before_target = target
        self._verify_absent_frames = 0
        self._phase_started_at = now
        self.stats.increment("collect_attempts")
        self._transition(SessionState.COLLECTING, "target_reached", now)
        self._emit(
            EventKind.COLLECT_ATTEMPT,
            f"collect attempt #{record.attempts} for {target.token_type}",
            {
                "target": target.to_dict(),
                "attempt": record.attempts,
                "max_attempts": self._active_profile.max_collect_attempts,
                "mechanic": self._mechanic.name,
            },
            now=now,
        )
        # The interaction mechanic is explicit and configurable; it is never
        # treated as proof of a successful collection by itself.
        if self._vision_movement and self._mechanic.name == "pointer_click":
            obs = target.observation
            self._control.move_mouse_to(frame.origin_x + obs.center[0], frame.origin_y + obs.center[1])
        action = self._mechanic.perform(self._control, target)
        self._last_collect_action = action

    def _tick_collecting(self, now: float) -> None:
        if self._phase_started_at is None:
            self._phase_started_at = now
            return
        delay_s = self._active_profile.collect_action_ms / 1000.0
        if now - self._phase_started_at + 1e-9 >= delay_s:
            self._phase_started_at = now
            self._transition(SessionState.VERIFYING, "collect_action_finished", now)

    def _tick_verifying(self, now: float, frame: Frame, observations: list[Observation]) -> None:
        verifier = self._verifier
        before_frame = self._before_frame
        before_target = self._before_target
        if verifier is None or before_frame is None or before_target is None:
            raise InvalidTransitionError("VERIFYING without before/after context")
        result = verifier.verify(
            before_frame.image, frame.image, before_target.observation, observations
        )
        record = self._active_failure
        attempts = record.attempts if record is not None else 0
        suppressed = bool(
            record is not None and record.attempts >= self._active_profile.max_collect_attempts
        )

        if result.confirmed:
            min_absence = int(self._active_profile.verify_min_absence_frames)
            if self._vision_movement:
                min_absence = max(2, min_absence)
            self._verify_absent_frames += 1
            if self._verify_absent_frames < min_absence:
                self.stats.increment("verify_pending")
                self._emit(
                    EventKind.VERIFY_PENDING,
                    f"target absent ({self._verify_absent_frames}/{min_absence} frames); collection pending",
                    {
                        "target": before_target.to_dict(),
                        "verification": result.to_dict(),
                        "absent_frames": self._verify_absent_frames,
                        "required_frames": min_absence,
                        "approach_confirmed": bool(self._vision_movement),
                    },
                    now=now,
                )
                return
            self.stats.increment("confirmed_collections")
            if record is not None:
                try:
                    self._failure_records.remove(record)
                except ValueError:
                    pass
            self._emit(
                EventKind.COLLECT_CONFIRMED,
                f"collection confirmed ({result.reason})",
                {
                    "target": before_target.to_dict(),
                    "attempt": attempts,
                    "verification": result.to_dict(),
                    "approach_confirmed": bool(self._vision_movement),
                    "absence_frames": self._verify_absent_frames,
                    "mechanic": self._last_collect_action.to_dict()
                    if self._last_collect_action is not None
                    else None,
                    "suppressed": False,
                },
                now=now,
            )
            self._before_frame = None
            self._before_target = None
            self._verify_absent_frames = 0
            self._active_failure = None
            self._last_collect_action = None
            self._phase_started_at = None
            self._target = None
            self._finish_collect_cycle("collect_confirmed", "confirmed", now)
            return

        self.stats.increment("unconfirmed_collections")
        if record is not None:
            record.next_retry_at = now + self._active_profile.retry_cooldown_ms / 1000.0
        self._emit(
            EventKind.COLLECT_UNCONFIRMED,
            f"collection NOT confirmed ({result.reason}); suppressed={suppressed}",
            {
                "target": before_target.to_dict(),
                "attempt": attempts,
                "max_attempts": self._active_profile.max_collect_attempts,
                "verification": result.to_dict(),
                "mechanic": self._last_collect_action.to_dict()
                if self._last_collect_action is not None
                else None,
                "suppressed": suppressed,
            },
            now=now,
        )
        self._before_frame = None
        self._before_target = None
        self._verify_absent_frames = 0
        self._active_failure = None
        self._last_collect_action = None
        self._phase_started_at = None
        self._target = None
        self._finish_collect_cycle("collect_unconfirmed", "unconfirmed", now)

    def _finish_collect_cycle(self, reason: str, outcome: str, now: float) -> None:
        if self._single_target:
            self._transition(SessionState.STOPPED, "single_target_test_complete", now)
            self._emit(
                EventKind.STOPPED,
                f"single-target test finished ({outcome})",
                {"emergency": False, "reason": "single_target_test_complete", "single_target": True, "outcome": outcome},
                now=now,
            )
            self._reset_session_fields()
            self._nav_session = None
            return
        self._transition(SessionState.FARMING, reason, now)


__all__ = ["Engine"]
