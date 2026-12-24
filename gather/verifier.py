"""Result verification based on observable frame changes, not disappearance alone."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

import cv2
import numpy as np

from vision.models import Observation


@dataclass(frozen=True)
class VerificationResult:
    confirmed: bool
    reason: str
    scene_change: float
    target_still_present: bool

    def to_dict(self) -> dict:
        return {
            "confirmed": self.confirmed,
            "reason": self.reason,
            "scene_change": round(float(self.scene_change), 6),
            "target_still_present": self.target_still_present,
        }


class FrameChangeVerifier:
    """Heuristic verifier for the MVP.

    A collection is *confirmed* only when:

      1. the target token is no longer detected around its previous bbox in
         the post-action frame, **and**
      2. the rest of the scene (outside the target bbox) changed by at least
         ``min_scene_change`` (mean absolute grayscale difference, 0..1).

    Thus a token that merely vanished without any other observable reaction
    is counted as unconfirmed.  Thresholds are heuristic and must be measured
    on real recorded frames; see docs/PLATFORMS.md.
    """

    def __init__(self, min_scene_change: float = 0.015, bbox_margin_px: int = 8) -> None:
        if not 0.0 <= min_scene_change <= 1.0:
            raise ValueError("min_scene_change must be within 0..1")
        if bbox_margin_px < 0:
            raise ValueError("bbox_margin_px must be non-negative")
        self.min_scene_change = float(min_scene_change)
        self.bbox_margin_px = int(bbox_margin_px)

    @staticmethod
    def _gray(image: np.ndarray) -> np.ndarray:
        if image.ndim == 2:
            return image.astype(np.float32)
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)

    def _target_still_present(self, target: Observation, after_observations: Sequence[Observation]) -> bool:
        x, y, width, height = target.bbox
        cx, cy = target.center
        radius = max(8.0, 0.30 * max(width, height))
        for observation in after_observations:
            if observation.token_type != target.token_type:
                continue
            ox, oy = observation.center
            if math.hypot(ox - cx, oy - cy) <= radius:
                return True
            # Also treat a heavily overlapping box as the same token.
            ax0, ay0 = x, y
            ax1, ay1 = x + width, y + height
            bx, by, bw, bh = observation.bbox
            bx0, by0, bx1, by1 = bx, by, bx + bw, by + bh
            inter = max(0, min(ax1, bx1) - max(ax0, bx0)) * max(0, min(ay1, by1) - max(ay0, by0))
            union = width * height + bw * bh - inter
            if union > 0 and inter / union >= 0.15:
                return True
        return False

    def verify(
        self,
        before_image: np.ndarray,
        after_image: np.ndarray,
        target: Observation,
        after_observations: Sequence[Observation],
    ) -> VerificationResult:
        if before_image is None or after_image is None:
            return VerificationResult(False, "missing_frame", 0.0, False)
        if before_image.ndim != 3 or after_image.ndim != 3:
            raise ValueError("verification frames must be BGR images")

        before = before_image
        after = after_image
        if before.shape[:2] != after.shape[:2]:
            after = cv2.resize(after, (before.shape[1], before.shape[0]), interpolation=cv2.INTER_AREA)

        present = self._target_still_present(target, after_observations)
        gray_before = self._gray(before)
        gray_after = self._gray(after)
        diff = np.abs(gray_after - gray_before) / 255.0

        height, width = diff.shape[:2]
        x, y, bw, bh = target.bbox
        margin = self.bbox_margin_px
        x0 = max(0, x - margin)
        y0 = max(0, y - margin)
        x1 = min(width, x + bw + margin)
        y1 = min(height, y + bh + margin)

        mask = np.ones((height, width), dtype=bool)
        if x1 > x0 and y1 > y0:
            mask[y0:y1, x0:x1] = False
        valid_pixels = int(mask.sum())
        if valid_pixels == 0:
            scene_change = 0.0
        else:
            scene_change = float(diff[mask].mean())

        if present:
            return VerificationResult(
                confirmed=False,
                reason="target_still_visible",
                scene_change=scene_change,
                target_still_present=True,
            )
        if scene_change + 1e-12 < self.min_scene_change:
            return VerificationResult(
                confirmed=False,
                reason="disappeared_without_observable_change",
                scene_change=scene_change,
                target_still_present=False,
            )
        return VerificationResult(
            confirmed=True,
            reason="target_disappeared_and_scene_changed",
            scene_change=scene_change,
            target_still_present=False,
        )


__all__ = ["FrameChangeVerifier", "VerificationResult"]
