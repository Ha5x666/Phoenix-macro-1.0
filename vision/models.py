"""Vision-layer data structures and errors."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class VisionError(RuntimeError):
    """Base error for computer vision failures."""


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "bbox": list(self.bbox),
            "confidence": round(float(self.confidence), 4),
            "scale": round(float(self.scale), 4),
        }
