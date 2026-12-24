"""Vision-layer data structures and errors."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class VisionError(RuntimeError):
    """Base error for computer vision failures."""


CLASSIFICATION_STATUSES = ("candidate", "confirmed", "ambiguous", "lost", "unknown")


class TemplateLoadError(VisionError):
    """A reference template cannot be loaded or is invalid."""


@dataclass(frozen=True)
class Observation:
    """A recognised object on a frame (coordinates are frame-local pixels)."""

    token_type: str
    bbox: tuple[int, int, int, int]  # x, y, width, height
    confidence: float
    observed_at: float
    scale: float = 1.0  # template scale that produced the best match
    track_id: int | None = None
    status: str = "candidate"
    runner_up: str | None = None
    runner_up_confidence: float = 0.0
    margin: float | None = None

    def __post_init__(self) -> None:
        x, y, width, height = self.bbox
        if width <= 0 or height <= 0:
            raise ValueError("observation bbox must have positive size")
        if x < 0 or y < 0:
            raise ValueError("observation bbox origin must be non-negative")
        scale = float(self.scale)
        if scale <= 0 or not (scale < float("inf")):
            raise ValueError("observation scale must be a positive finite number")
        if self.track_id is not None and (isinstance(self.track_id, bool) or not isinstance(self.track_id, int) or self.track_id < 1):
            raise ValueError("observation track_id must be a positive integer or None")
        if self.status not in CLASSIFICATION_STATUSES:
            raise ValueError(f"unsupported observation status: {self.status!r}")
        if self.runner_up is not None and not isinstance(self.runner_up, str):
            raise ValueError("observation runner_up must be a string or None")
        if not 0.0 <= float(self.runner_up_confidence) <= 1.0:
            raise ValueError("observation runner_up_confidence must be within 0..1")
        if self.margin is not None and not (float(self.margin) == float(self.margin)):
            raise ValueError("observation margin must be finite or None")

    @property
    def center(self) -> tuple[float, float]:
        x, y, width, height = self.bbox
        return (x + width / 2.0, y + height / 2.0)

    @property
    def area(self) -> int:
        return self.bbox[2] * self.bbox[3]

    def to_dict(self) -> dict[str, Any]:
        data = {
            "token_type": self.token_type,
            "bbox": list(self.bbox),
            "center": [round(self.center[0], 1), round(self.center[1], 1)],
            "confidence": round(float(self.confidence), 4),
            "observed_at": round(float(self.observed_at), 4),
            "scale": round(float(self.scale), 4),
        }
        if self.track_id is not None:
            data["track_id"] = int(self.track_id)
        data["status"] = self.status
        if self.runner_up is not None:
            data["runner_up"] = self.runner_up
            data["runner_up_confidence"] = round(float(self.runner_up_confidence), 4)
        if self.margin is not None:
            data["margin"] = round(float(self.margin), 4)
        return data


@dataclass(frozen=True)
class LandmarkMatch:
    landmark_id: str
    bbox: tuple[int, int, int, int]
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "landmark_id": self.landmark_id,
            "bbox": list(self.bbox),
            "confidence": round(float(self.confidence), 4),
        }


@dataclass(frozen=True)
class RawMatch:
    label: str
    bbox: tuple[int, int, int, int]
    confidence: float
    scale: float = 1.0
    runner_up: str | None = None
    runner_up_confidence: float = 0.0
    margin: float | None = None
    ambiguous: bool = False
    status: str = "candidate"

    def to_dict(self) -> dict[str, Any]:
        data = {
            "label": self.label,
            "bbox": list(self.bbox),
            "confidence": round(float(self.confidence), 4),
            "scale": round(float(self.scale), 4),
            "status": self.status,
            "ambiguous": bool(self.ambiguous),
        }
        if self.runner_up is not None:
            data["runner_up"] = self.runner_up
            data["runner_up_confidence"] = round(float(self.runner_up_confidence), 4)
        if self.margin is not None:
            data["margin"] = round(float(self.margin), 4)
        return data
