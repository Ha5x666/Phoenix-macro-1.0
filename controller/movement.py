"""Character-movement primitives and optional observable-progress feedback.

The module only defines normal key presses (through the existing Controller
interface) and *observable frame feedback*.  Sending a key press is never
treated as proof that the character moved; the game's real keys, camera
behaviour and movement response still have to be calibrated in an allowed
environment.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

DIRECTION_KEYS: dict[str, str] = {
    "forward": "w",
    "back": "s",
    "left": "a",
    "right": "d",
}

CAMERA_KEYS: dict[str, str] = {
    "camera_left": "left",
    "camera_right": "right",
    "camera_up": "up",
    "camera_down": "down",
}


@dataclass(frozen=True)
class MovementFeedbackResult:
    """Result of comparing two observable frames (not world coordinates)."""

    progress: bool | None
    change: float
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "progress": self.progress,
            "change": round(float(self.change), 6),
            "reason": self.reason,
        }


class FrameProgressFeedback:
    """Generic frame-difference feedback for progress / no-progress detection.

    A meaningful change between before/after frames is treated as *observable
    scene progress* (``progress=True``); a nearly static frame is treated as
    no observable progress (``progress=False``).  This is not a claim about
    world-space displacement and must be calibrated on real frames.
    """

    def __init__(self, min_change: float = 0.005) -> None:
        if not 0.0 <= float(min_change) <= 1.0:
            raise ValueError("min_change must be within 0..1")
        self.min_change = float(min_change)

    @staticmethod
    def _gray(image: np.ndarray) -> np.ndarray:
        array = np.asarray(image)
        if array.ndim == 2:
            return array.astype(np.float32)
        if array.ndim == 3:
            return cv2.cvtColor(array, cv2.COLOR_BGR2GRAY).astype(np.float32)
        raise ValueError("frame image must have 2 or 3 dimensions")

    def compare(self, before: np.ndarray | None, after: np.ndarray | None) -> MovementFeedbackResult:
        if before is None or after is None:
            return MovementFeedbackResult(None, 0.0, "missing_frames")
        before_array = np.asarray(before)
        after_array = np.asarray(after)
        if before_array.size == 0 or after_array.size == 0:
            return MovementFeedbackResult(None, 0.0, "empty_frames")
        try:
            gray_before = self._gray(before_array)
            gray_after = self._gray(after_array)
        except (ValueError, cv2.error):
            return MovementFeedbackResult(None, 0.0, "invalid_frames")
        if gray_before.shape != gray_after.shape:
            gray_after = cv2.resize(
                gray_after,
                (gray_before.shape[1], gray_before.shape[0]),
                interpolation=cv2.INTER_AREA,
            )
        change = float(np.abs(gray_after - gray_before).mean() / 255.0)
        if change + 1e-12 >= self.min_change:
            return MovementFeedbackResult(True, change, "scene_changed")
        return MovementFeedbackResult(False, change, "no_observable_change")


class MovementSupervisor:
    """Track feedback over repeated steps and raise ``stuck`` after N misses."""

    def __init__(self, *, stuck_after: int = 3) -> None:
        if int(stuck_after) <= 0:
            raise ValueError("stuck_after must be positive")
        self.stuck_after = int(stuck_after)
        self.no_progress_steps = 0
        self.total_steps = 0

    @property
    def stuck(self) -> bool:
        return self.no_progress_steps >= self.stuck_after

    def reset(self) -> None:
        self.no_progress_steps = 0
        self.total_steps = 0

    def observe(self, result: MovementFeedbackResult | None) -> bool:
        """Update counters and return True when no-progress threshold is reached."""
        self.total_steps += 1
        if result is None or result.progress is None:
            return self.stuck
        if result.progress:
            self.no_progress_steps = 0
        else:
            self.no_progress_steps += 1
        return self.stuck


__all__ = [
    "CAMERA_KEYS",
    "DIRECTION_KEYS",
    "FrameProgressFeedback",
    "MovementFeedbackResult",
    "MovementSupervisor",
]
