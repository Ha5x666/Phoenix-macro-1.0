"""Small OpenCV overlay helper for diagnostics and the GUI preview."""

from __future__ import annotations

import cv2
import numpy as np

from .models import Observation


def annotate_frame(
    image_bgr: np.ndarray,
    observations: list[Observation],
    proposed: Observation | None = None,
) -> np.ndarray:
    """Return a copy of the frame with token boxes and labels drawn on it.

    ``proposed`` (optional) is highlighted as the AI Gather target.
    """
    canvas = np.ascontiguousarray(image_bgr.copy())
    for obs in observations:
        x, y, width, height = obs.bbox
        color = (0, 220, 0) if obs.confidence >= 0.85 else (0, 180, 255)
        cv2.rectangle(canvas, (x, y), (x + width, y + height), color, 2)
        label = f"{obs.token_type} {obs.confidence:.2f}"
        font_scale = 0.45
        (text_w, text_h), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
        text_y = max(text_h + 4, y - 4)
        cv2.rectangle(canvas, (x, text_y - text_h - 3), (x + text_w + 4, text_y + baseline + 2), (0, 0, 0), -1)
        cv2.putText(
            canvas,
            label,
            (x + 2, text_y - 1),
            cv2.FONT_HERSHEY_SIMPLEX,
            font_scale,
            color,
            1,
            cv2.LINE_AA,
        )
    if proposed is not None:
        x, y, width, height = proposed.bbox
        cv2.rectangle(canvas, (x - 2, y - 2), (x + width + 2, y + height + 2), (255, 0, 255), 3)
        label = f"TARGET {proposed.token_type} {proposed.confidence:.2f}"
        (text_w, text_h), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)
        text_y = min(canvas.shape[0] - baseline - 2, y + height + text_h + 4)
        cv2.rectangle(canvas, (x, text_y - text_h - 3), (x + text_w + 4, text_y + baseline + 2), (0, 0, 0), -1)
        cv2.putText(
            canvas,
            label,
            (x + 2, text_y - 1),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.48,
            (255, 0, 255),
            1,
            cv2.LINE_AA,
        )
    return canvas


__all__ = ["annotate_frame"]
