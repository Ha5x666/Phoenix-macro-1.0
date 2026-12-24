"""OpenCV overlay helper for diagnostics, dataset frames and the GUI preview."""

from __future__ import annotations

from typing import Mapping, Sequence

import cv2
import numpy as np

from .models import Observation

_STATUS_COLORS_BGR = {
    "confirmed": (0, 220, 0),      # green
    "candidate": (0, 220, 255),    # yellow
    "ambiguous": (0, 140, 255),    # orange
    "lost": (150, 150, 150),       # gray
    "unknown": (180, 180, 180),
}
_STATUS_FALLBACK_LABELS = {
    "confirmed": "confirmed",
    "candidate": "candidate",
    "ambiguous": "ambiguous",
    "lost": "lost",
    "unknown": "unknown",
}


def status_color_bgr(status: str | None) -> tuple[int, int, int]:
    return _STATUS_COLORS_BGR.get(str(status or "candidate"), _STATUS_COLORS_BGR["candidate"])


def _draw_label(canvas: np.ndarray, x: int, y: int, lines: Sequence[str], color: tuple[int, int, int], font_scale: float = 0.42) -> None:
    if not lines:
        return
    thickness = 1
    sizes = [cv2.getTextSize(line, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness) for line in lines]
    line_height = max(size[0][1] for size in sizes) + 4
    baseline = max(size[1] for size in sizes)
    box_w = max(size[0][0] for size in sizes) + 8
    total_h = line_height * len(lines) + baseline + 4
    height, width = canvas.shape[:2]
    top = y - total_h
    if top < 0:
        top = min(height - total_h - 1, y + 4)
    top = max(0, top)
    left = max(0, min(x, width - box_w - 1))
    cv2.rectangle(canvas, (left, top), (left + box_w, top + total_h), (0, 0, 0), -1)
    cv2.rectangle(canvas, (left, top), (left + box_w, top + total_h), color, 1)
    text_y = top + line_height
    for line, (size, _base) in zip(lines, sizes):
        cv2.putText(
            canvas,
            line,
            (left + 4, text_y - 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            font_scale,
            color,
            1,
            cv2.LINE_AA,
        )
        text_y += line_height


def annotate_frame(
    image_bgr: np.ndarray,
    observations: Sequence[Observation],
    proposed: Observation | None = None,
    *,
    display_names: Mapping[str, str] | None = None,
    status_labels: Mapping[str, str] | None = None,
    highlight_bbox: tuple[int, int, int, int] | None = None,
    show_details: bool = True,
) -> np.ndarray:
    """Return a copy of the frame with boxes, localized labels and diagnostics.

    Colors: green confirmed, yellow candidate, orange ambiguous, gray lost.
    ``proposed`` highlights the AI Gather target.  ``highlight_bbox`` draws an
    extra selection rectangle used by the GUI object list.
    """
    canvas = np.ascontiguousarray(image_bgr.copy())
    names = dict(display_names or {})
    labels = dict(status_labels or {})
    height, width = canvas.shape[:2]
    for obs in observations:
        x, y, bw, bh = (int(value) for value in obs.bbox)
        status = getattr(obs, "status", "candidate") or "candidate"
        color = status_color_bgr(status)
        cv2.rectangle(canvas, (x, y), (x + bw, y + bh), color, 2)
        name = names.get(obs.token_type, obs.token_type)
        confidence_pct = int(round(float(obs.confidence) * 100.0))
        status_text = labels.get(status, _STATUS_FALLBACK_LABELS.get(status, status))
        lines = [f"{name} {confidence_pct}% [{status_text}]"]
        if show_details:
            details = f"ID {getattr(obs, 'track_id', None) if getattr(obs, 'track_id', None) is not None else '—'} · x{float(getattr(obs, 'scale', 1.0)):.2f}"
            if status == "ambiguous" and getattr(obs, "runner_up", None):
                runner_name = names.get(obs.runner_up, obs.runner_up)
                details += f" · ? {runner_name}"
            lines.append(details)
        _draw_label(canvas, x, y, lines, color)
    if proposed is not None:
        x, y, bw, bh = (int(value) for value in proposed.bbox)
        color = (255, 0, 255)
        cv2.rectangle(canvas, (max(0, x - 3), max(0, y - 3)), (min(width - 1, x + bw + 3), min(height - 1, y + bh + 3)), color, 3)
        name = names.get(proposed.token_type, proposed.token_type)
        confidence_pct = int(round(float(proposed.confidence) * 100.0))
        status_text = labels.get("target", "TARGET")
        _draw_label(canvas, x, min(height - 4, y + bh + 4), [f"{status_text}: {name} {confidence_pct}%"], color, 0.45)
    if highlight_bbox is not None:
        x, y, bw, bh = (int(value) for value in highlight_bbox)
        cv2.rectangle(canvas, (max(0, x - 5), max(0, y - 5)), (min(width - 1, x + bw + 5), min(height - 1, y + bh + 5)), (255, 255, 255), 2)
    return canvas


__all__ = ["annotate_frame", "status_color_bgr"]
