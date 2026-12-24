"""Vision-guided closed-loop character movement toward a detected target.

This module moves the *character* with ordinary movement keys (W/A/S/D) based
on the target's position relative to the calibrated on-screen player anchor.
It requires an explicit calibration (``MovementSettings.calibrated`` and
``player_anchor``); without calibration it refuses to send movement keys and
reports ``movement_uncalibrated`` instead of pretending to arrive.

Key mapping is screen-relative: target left/right of the anchor presses A/D,
target above/below presses W/S.  This mapping and the player anchor must be
confirmed on a permitted test server.  Progress is judged only from fresh
frames: the target must get measurably closer to the anchor; repeated lack of
progress raises :class:`MovementNoProgressError` and releases all keys.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping

from capture.models import Frame
from config.models import MovementSettings
from controller.base import Controller
from controller.movement import DIRECTION_KEYS

from .errors import NavigationError, StuckError


class MovementCalibrationError(NavigationError):
    """Player anchor / key mapping is not calibrated; movement is refused."""


class MovementNoProgressError(StuckError):
    """Fresh frames show no measurable approach progress although keys were sent."""


@dataclass(frozen=True)
class MovementResult:
    arrived: bool
    command_sent: bool
    pulse_active: bool
    progress: bool | None
    reason: str
    keys: tuple[str, ...]
    target_x: float | None = None
    target_y: float | None = None
    player_x: float | None = None
    player_y: float | None = None
    distance: float | None = None
    player_calibrated: bool = False
    target_track_id: int | None = None

    def to_dict(self) -> dict:
        return {
            "arrived": self.arrived,
            "command_sent": self.command_sent,
            "pulse_active": self.pulse_active,
            "progress": self.progress,
            "reason": self.reason,
            "keys": list(self.keys),
            "target_x": round(self.target_x, 1) if self.target_x is not None else None,
            "target_y": round(self.target_y, 1) if self.target_y is not None else None,
            "player_x": round(self.player_x, 1) if self.player_x is not None else None,
            "player_y": round(self.player_y, 1) if self.player_y is not None else None,
            "distance": round(self.distance, 2) if self.distance is not None else None,
            "player_calibrated": self.player_calibrated,
            "target_track_id": self.target_track_id,
        }


class CharacterMover:
    """Closed-loop movement controller driven by fresh frames.

    ``tick(now, frame, target)`` is called by the engine in TARGETING.  The
    mover sends short key pulses toward the calibrated player anchor and
    releases them after ``pulse_ms``.  It measures distance on the next fresh
    frame; arrival requires ``arrive_confirm_frames`` consecutive fresh frames
    within ``arrive_radius_px``.
    """

    def __init__(
        self,
        controller: Controller,
        settings: MovementSettings,
        *,
        direction_keys: Mapping[str, str] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.controller = controller
        self.settings = settings
        self.direction_keys = dict(direction_keys or DIRECTION_KEYS)
        self._active_keys: tuple[str, ...] = ()
        self._pulse_deadline: float | None = None
        self._pulse_sent_at: float | None = None
        self._last_distance: float | None = None
        self._best_distance: float | None = None
        self._no_progress = 0
        self._pulses_sent = 0
        self._arrive_streak = 0
        self._started_at: float | None = None
        self._last_result: MovementResult | None = None
        self._last_reason = "idle"

    # ------------------------------------------------------------------ properties
    @property
    def active_keys(self) -> tuple[str, ...]:
        return self._active_keys

    @property
    def pulses_sent(self) -> int:
        return self._pulses_sent

    @property
    def no_progress_steps(self) -> int:
        return self._no_progress

    @property
    def last_result(self) -> MovementResult | None:
        return self._last_result

    @property
    def last_reason(self) -> str:
        return self._last_reason

    def reset(self) -> None:
        self.abort()
        self._last_distance = None
        self._best_distance = None
        self._no_progress = 0
        self._pulses_sent = 0
        self._arrive_streak = 0
        self._started_at = None
        self._last_reason = "idle"

    def abort(self) -> None:
        """Release active movement keys; safe to call repeatedly."""
        keys = self._active_keys
        self._active_keys = ()
        self._pulse_deadline = None
        self._pulse_sent_at = None
        for key in keys:
            try:
                self.controller.key_up(key)
            except Exception:
                pass

    # ------------------------------------------------------------------ helpers
    def _player_position(self, frame: Frame) -> tuple[float, float] | None:
        anchor = self.settings.player_anchor
        if not self.settings.calibrated or anchor is None:
            return None
        return (float(anchor[0]) * frame.width, float(anchor[1]) * frame.height)

    def _release_pulse(self, now: float) -> None:
        keys = self._active_keys
        self._active_keys = ()
        self._pulse_deadline = None
        self._pulse_sent_at = None
        for key in keys:
            self.controller.key_up(key)

    def _keys_for_direction(self, dx: float, dy: float, radius: float) -> tuple[str, ...]:
        # Screen-relative mapping: y grows downward, so target above player means forward.
        deadzone = max(6.0, min(24.0, radius * 0.25))
        keys: list[str] = []
        if abs(dx) > deadzone:
            keys.append(self.direction_keys["right" if dx > 0 else "left"])
        if abs(dy) > deadzone:
            keys.append(self.direction_keys["forward" if dy < 0 else "back"])
        if not keys:
            axis = self.direction_keys["right" if dx >= 0 else "left"] if abs(dx) >= abs(dy) else self.direction_keys["forward" if dy < 0 else "back"]
            keys.append(axis)
        # At most two keys per pulse to keep movement predictable.
        return tuple(keys[:2])

    def _result(
        self,
        *,
        arrived: bool,
        command_sent: bool,
        pulse_active: bool,
        progress: bool | None,
        reason: str,
        keys: Iterable[str] = (),
        target_x: float | None = None,
        target_y: float | None = None,
        player_x: float | None = None,
        player_y: float | None = None,
        distance: float | None = None,
        player_calibrated: bool = False,
        track_id: int | None = None,
    ) -> MovementResult:
        result = MovementResult(
            arrived=arrived,
            command_sent=command_sent,
            pulse_active=pulse_active,
            progress=progress,
            reason=reason,
            keys=tuple(keys),
            target_x=target_x,
            target_y=target_y,
            player_x=player_x,
            player_y=player_y,
            distance=distance,
            player_calibrated=player_calibrated,
            target_track_id=track_id,
        )
        self._last_result = result
        self._last_reason = reason
        return result

    # ------------------------------------------------------------------ tick
    def tick(self, now: float, frame: Frame, target: object | None) -> MovementResult:
        now = float(now)
        if not self.settings.calibrated or self.settings.player_anchor is None:
            self.abort()
            reason = "movement_uncalibrated"
            self._last_reason = reason
            raise MovementCalibrationError(
                "character movement is not calibrated: set a calibrated player anchor in an allowed test environment"
            )
        player = self._player_position(frame)
        assert player is not None
        player_x, player_y = player

        if target is None:
            self.abort()
            self._last_reason = "target_lost"
            return self._result(
                arrived=False,
                command_sent=False,
                pulse_active=False,
                progress=None,
                reason="target_lost",
                player_x=player_x,
                player_y=player_y,
                player_calibrated=True,
            )

        observation = getattr(target, "observation", target)
        target_x, target_y = observation.center
        track_id = getattr(observation, "track_id", None)
        distance = math.hypot(target_x - player_x, target_y - player_y)
        radius = float(self.settings.arrive_radius_px)

        if self._started_at is None:
            self._started_at = now
        timeout_s = self.settings.approach_timeout_ms / 1000.0
        if now - self._started_at > timeout_s + 1e-9:
            self.abort()
            raise MovementNoProgressError(
                f"character did not approach target '{observation.token_type}' within "
                f"{self.settings.approach_timeout_ms} ms (distance={distance:.1f}px)"
            )

        # Arrival requires consecutive fresh frames within radius (no cursor teleport).
        if distance <= radius:
            if self._active_keys:
                self._release_pulse(now)
            self._arrive_streak += 1
            self._last_distance = distance
            self._best_distance = distance if self._best_distance is None else min(self._best_distance, distance)
            if self._arrive_streak >= int(self.settings.arrive_confirm_frames):
                return self._result(
                    arrived=True,
                    command_sent=False,
                    pulse_active=False,
                    progress=True,
                    reason="within_arrive_radius",
                    target_x=target_x,
                    target_y=target_y,
                    player_x=player_x,
                    player_y=player_y,
                    distance=distance,
                    player_calibrated=True,
                    track_id=track_id,
                )
            return self._result(
                arrived=False,
                command_sent=False,
                pulse_active=False,
                progress=True,
                reason="arrival_confirming",
                target_x=target_x,
                target_y=target_y,
                player_x=player_x,
                player_y=player_y,
                distance=distance,
                player_calibrated=True,
                track_id=track_id,
            )

        self._arrive_streak = 0
        progress: bool | None = None

        # Finish an active pulse before evaluating progress on this fresh frame.
        if self._active_keys:
            if now + 1e-9 < float(self._pulse_deadline or 0.0):
                return self._result(
                    arrived=False,
                    command_sent=False,
                    pulse_active=True,
                    progress=None,
                    reason="movement_pulse_active",
                    keys=self._active_keys,
                    target_x=target_x,
                    target_y=target_y,
                    player_x=player_x,
                    player_y=player_y,
                    distance=distance,
                    player_calibrated=True,
                    track_id=track_id,
                )
            self._release_pulse(now)
            if self._last_distance is not None:
                improvement = self._last_distance - distance
                progress = improvement >= float(self.settings.min_progress_px)
                if progress:
                    self._no_progress = 0
                else:
                    self._no_progress += 1
                if self._no_progress >= int(self.settings.stuck_after_pulses):
                    self._last_distance = distance
                    raise MovementNoProgressError(
                        f"no movement progress toward '{observation.token_type}' after "
                        f"{self._no_progress} pulses (distance={distance:.1f}px, "
                        f"needed {float(self.settings.min_progress_px):.1f}px improvement)"
                    )

        self._last_distance = distance
        if self._best_distance is None or distance < self._best_distance:
            self._best_distance = distance

        if self._pulses_sent >= int(self.settings.max_pulses):
            self._last_reason = "max_pulses_reached"
            raise MovementNoProgressError(
                f"target '{observation.token_type}' not reached after {self._pulses_sent} movement pulses "
                f"(distance={distance:.1f}px)"
            )

        dx = target_x - player_x
        dy = target_y - player_y
        keys = self._keys_for_direction(dx, dy, radius)
        for key in keys:
            self.controller.key_down(key)
        self._active_keys = keys
        self._pulse_sent_at = now
        self._pulse_deadline = now + float(self.settings.pulse_ms) / 1000.0
        self._pulses_sent += 1
        return self._result(
            arrived=False,
            command_sent=True,
            pulse_active=True,
            progress=progress,
            reason="movement_pulse_started",
            keys=keys,
            target_x=target_x,
            target_y=target_y,
            player_x=player_x,
            player_y=player_y,
            distance=distance,
            player_calibrated=True,
            track_id=track_id,
        )


__all__ = [
    "CharacterMover",
    "MovementCalibrationError",
    "MovementNoProgressError",
    "MovementResult",
]
