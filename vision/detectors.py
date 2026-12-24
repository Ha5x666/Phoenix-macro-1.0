"""Token and landmark detectors built on :class:`TemplateMatcher`."""

from __future__ import annotations

import logging
import math
import time

import numpy as np
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, Sequence, runtime_checkable

from config.catalog import Catalog
from config.models import Profile
from capture.models import Frame

from .matcher import ReferenceTemplate, TemplateMatcher, load_reference_template
from .models import LandmarkMatch, Observation, TemplateLoadError

logger = logging.getLogger(__name__)


@runtime_checkable
class TokenDetector(Protocol):
    def detect(self, frame: Frame) -> list[Observation]: ...


@runtime_checkable
class LandmarkDetectorProtocol(Protocol):
    def detect(self, frame: Frame) -> list[LandmarkMatch]: ...


@dataclass
class _TokenTrack:
    track_id: int
    token_type: str
    bbox: tuple[int, int, int, int]
    confidence: float
    scale: float
    missed: int = 0

    @property
    def center(self) -> tuple[float, float]:
        x, y, w, h = self.bbox
        return (x + w / 2.0, y + h / 2.0)


def _normalise_rect(rect: Sequence[float] | None, name: str) -> tuple[float, float, float, float]:
    if rect is None:
        return (0.0, 0.0, 1.0, 1.0)
    if len(rect) != 4:
        raise ValueError(f"{name} must have four normalized values")
    x, y, w, h = (float(value) for value in rect)
    if not all(math.isfinite(value) for value in (x, y, w, h)):
        raise ValueError(f"{name} values must be finite")
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > 1.0001 or y + h > 1.0001:
        raise ValueError(f"{name} must be a normalized rect within 0..1")
    return (x, y, w, h)


class TemplateTokenDetector:
    """Recognise catalogued token/effect templates on a frame.

    Optional ROI/exclusion regions, multi-frame object tracking and template
    caching keep the pipeline fast.  Tracking re-matches each known object in a
    small ROI around its previous bbox and performs a full-frame scan only on
    the first frame and every ``full_scan_interval`` frames.  Coordinates in
    observations always stay in full-frame pixels.
    """

    def __init__(
        self,
        templates: list[ReferenceTemplate],
        *,
        confidence_threshold: float = 0.90,
        scales: tuple[float, ...] = (0.75, 1.0),
        max_per_template: int = 2,
        max_detections: int = 128,
        roi: Sequence[float] | None = None,
        exclude_regions: Sequence[Sequence[float]] | None = None,
        tracking: bool = False,
        full_scan_interval: int = 10,
        search_margin_px: int = 48,
        track_threshold_margin: float = 0.03,
        max_missed_frames: int = 1,
    ) -> None:
        if int(full_scan_interval) < 1:
            raise ValueError("full_scan_interval must be >= 1")
        if int(search_margin_px) < 0:
            raise ValueError("search_margin_px must be non-negative")
        if not 0.0 <= float(track_threshold_margin) <= 0.5:
            raise ValueError("track_threshold_margin must be within 0..0.5")
        if int(max_missed_frames) < 0:
            raise ValueError("max_missed_frames must be non-negative")
        self.confidence_threshold = float(confidence_threshold)
        self.scales = tuple(scales)
        self.roi = _normalise_rect(roi, "roi")
        self.exclude_regions = tuple(
            _normalise_rect(item, f"exclude_regions[{index}]")
            for index, item in enumerate(exclude_regions or ())
        )
        self.tracking = bool(tracking)
        self.full_scan_interval = int(full_scan_interval)
        self.search_margin_px = int(search_margin_px)
        self.track_threshold_margin = float(track_threshold_margin)
        self.max_missed_frames = int(max_missed_frames)
        self._matcher = TemplateMatcher(
            templates,
            scales=self.scales,
            threshold=self.confidence_threshold,
            max_per_template=max_per_template,
            max_detections=max_detections,
        )
        self._tracks: list[_TokenTrack] = []
        self._next_track_id = 1
        self._frame_index = 0
        self.full_scans = 0
        self.tracked_matches = 0
        self._last_full_scan_frame = -10**9

    @classmethod
    def from_catalog(
        cls,
        catalog: Catalog,
        *,
        confidence_threshold: float = 0.85,
        scales: tuple[float, ...] = (0.75, 1.0),
        roi: Sequence[float] | None = None,
        exclude_regions: Sequence[Sequence[float]] | None = None,
        tracking: bool = False,
        full_scan_interval: int = 10,
        max_per_template: int = 2,
    ) -> "TemplateTokenDetector":
        templates: list[ReferenceTemplate] = []
        for token_id in catalog.token_order:
            path = catalog.token_path(token_id)
            try:
                templates.append(load_reference_template(path, label=token_id))
            except TemplateLoadError as exc:
                logger.warning("skipping template %s: %s", path, exc)
        if not templates:
            raise TemplateLoadError("token catalog contains no loadable templates")
        return cls(
            templates,
            confidence_threshold=confidence_threshold,
            scales=scales,
            roi=roi,
            exclude_regions=exclude_regions,
            tracking=tracking,
            full_scan_interval=full_scan_interval,
            max_per_template=max_per_template,
        )

    @property
    def template_count(self) -> int:
        return len(self._matcher.labels)

    @property
    def threshold(self) -> float:
        return float(self._matcher.threshold)

    @property
    def tracks(self) -> tuple[_TokenTrack, ...]:
        return tuple(self._tracks)

    def reset_tracking(self) -> None:
        self._tracks.clear()
        self._frame_index = 0
        self._last_full_scan_frame = -10**9

    # ------------------------------------------------------------------ geometry/ROI helpers
    def _roi_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        x0 = max(0, min(width, int(round(self.roi[0] * width))))
        y0 = max(0, min(height, int(round(self.roi[1] * height))))
        x1 = max(x0 + 1, min(width, int(round((self.roi[0] + self.roi[2]) * width))))
        y1 = max(y0 + 1, min(height, int(round((self.roi[1] + self.roi[3]) * height))))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return (0, 0, width, height)
        return (x0, y0, x1, y1)

    def _allowed_bbox(self, bbox: tuple[int, int, int, int], width: int, height: int) -> bool:
        x, y, w, h = bbox
        cx = (x + w / 2.0) / max(1, width)
        cy = (y + h / 2.0) / max(1, height)
        rx0, ry0, rx1, ry1 = self._roi_pixels(width, height)
        px, py = cx * width, cy * height
        if not (rx0 <= px < rx1 and ry0 <= py < ry1):
            return False
        for ex, ey, ew, eh in self.exclude_regions:
            if ex <= cx <= ex + ew and ey <= cy <= ey + eh:
                return False
        return True

    def _full_scan(self, frame: Frame) -> list[Observation]:
        image = np.ascontiguousarray(frame.image)
        frame_h, frame_w = image.shape[:2]
        x0, y0, x1, y1 = self._roi_pixels(frame_w, frame_h)
        crop = image[y0:y1, x0:x1]
        if self.exclude_regions:
            crop = crop.copy()
            for ex, ey, ew, eh in self.exclude_regions:
                ex0 = max(0, int(round(ex * frame_w)) - x0)
                ey0 = max(0, int(round(ey * frame_h)) - y0)
                ex1 = min(crop.shape[1], int(round((ex + ew) * frame_w)) - x0)
                ey1 = min(crop.shape[0], int(round((ey + eh) * frame_h)) - y0)
                if ex1 > ex0 and ey1 > ey0:
                    crop[ey0:ey1, ex0:ex1] = 0
        matches = self._matcher.match(crop)
        timestamp = float(frame.timestamp) if frame.timestamp is not None else time.monotonic()
        observations: list[Observation] = []
        for match in matches:
            bbox = (match.bbox[0] + x0, match.bbox[1] + y0, match.bbox[2], match.bbox[3])
            if not self._allowed_bbox(bbox, frame_w, frame_h):
                continue
            observations.append(
                Observation(
                    token_type=match.label,
                    bbox=bbox,
                    confidence=match.confidence,
                    observed_at=timestamp,
                    scale=match.scale,
                )
            )
        return observations

    # ------------------------------------------------------------------ tracking
    def _assign_tracks(self, observations: list[Observation]) -> list[Observation]:
        existing = self._tracks
        used: set[int] = set()
        tracks: list[_TokenTrack] = []
        matched_obs: list[Observation | None] = [None] * len(observations)
        for obs_index, obs in enumerate(observations):
            best_index = -1
            best_distance = math.inf
            for track_index, track in enumerate(existing):
                if track_index in used or track.token_type != obs.token_type:
                    continue
                tx, ty = track.center
                ox, oy = obs.center
                distance = math.hypot(tx - ox, ty - oy)
                if distance <= 120.0 and distance < best_distance:
                    best_distance = distance
                    best_index = track_index
            if best_index >= 0:
                used.add(best_index)
                track = existing[best_index]
                track.bbox = obs.bbox
                track.confidence = obs.confidence
                track.scale = obs.scale
                track.missed = 0
                tracks.append(track)
                matched_obs[obs_index] = Observation(
                    token_type=obs.token_type,
                    bbox=obs.bbox,
                    confidence=obs.confidence,
                    observed_at=obs.observed_at,
                    scale=obs.scale,
                    track_id=track.track_id,
                )
            else:
                track = _TokenTrack(
                    track_id=self._next_track_id,
                    token_type=obs.token_type,
                    bbox=obs.bbox,
                    confidence=obs.confidence,
                    scale=obs.scale,
                )
                self._next_track_id += 1
                tracks.append(track)
                matched_obs[obs_index] = Observation(
                    token_type=obs.token_type,
                    bbox=obs.bbox,
                    confidence=obs.confidence,
                    observed_at=obs.observed_at,
                    scale=obs.scale,
                    track_id=track.track_id,
                )
        self._tracks = tracks
        return [obs for obs in matched_obs if obs is not None]

    def _track_frame(self, frame: Frame) -> list[Observation]:
        timestamp = float(frame.timestamp) if frame.timestamp is not None else time.monotonic()
        image = np.ascontiguousarray(frame.image)
        frame_h, frame_w = image.shape[:2]
        observations: list[Observation] = []
        kept: list[_TokenTrack] = []
        track_threshold = max(0.5, self.confidence_threshold - self.track_threshold_margin)
        for track in self._tracks:
            if not self._allowed_bbox(track.bbox, frame_w, frame_h):
                track.missed += 1
                if track.missed <= self.max_missed_frames:
                    kept.append(track)
                continue
            raw = self._matcher.match_tracked(
                image,
                label=track.token_type,
                scale=track.scale,
                bbox=track.bbox,
                search_margin_px=self.search_margin_px,
                threshold=track_threshold,
            )
            if raw is None or not self._allowed_bbox(raw.bbox, frame_w, frame_h):
                track.missed += 1
                if track.missed <= self.max_missed_frames:
                    kept.append(track)
                continue
            track.bbox = raw.bbox
            track.confidence = raw.confidence
            track.missed = 0
            kept.append(track)
            self.tracked_matches += 1
            observations.append(
                Observation(
                    token_type=track.token_type,
                    bbox=raw.bbox,
                    confidence=raw.confidence,
                    observed_at=timestamp,
                    scale=raw.scale,
                    track_id=track.track_id,
                )
            )
        self._tracks = kept
        return observations

    # ------------------------------------------------------------------ public API
    def detect(self, frame: Frame) -> list[Observation]:
        self._frame_index += 1
        if not self.tracking:
            return self._full_scan(frame)
        due_scan = (
            not self._tracks
            or self._frame_index == 1
            or self._frame_index - self._last_full_scan_frame >= self.full_scan_interval
        )
        if due_scan:
            self._last_full_scan_frame = self._frame_index
            self.full_scans += 1
            observations = self._full_scan(frame)
            return self._assign_tracks(observations)
        return self._track_frame(frame)


class TemplateLandmarkDetector:
    """Detect arrival landmarks from PNG templates in a directory.

    Landmark templates are separate from token assets because real game
    landmark frames have not been collected yet.
    """

    def __init__(
        self,
        landmarks_dir: Path | str,
        *,
        confidence_threshold: float = 0.82,
        scales: tuple[float, ...] = (0.5, 0.75, 1.0, 1.25),
    ) -> None:
        self.landmarks_dir = Path(landmarks_dir)
        self.confidence_threshold = float(confidence_threshold)
        self.scales = tuple(scales)
        templates: list[ReferenceTemplate] = []
        if self.landmarks_dir.is_dir():
            for path in sorted(self.landmarks_dir.glob("*.png"), key=lambda p: p.name.casefold()):
                try:
                    templates.append(load_reference_template(path, label=path.stem))
                except TemplateLoadError as exc:
                    logger.warning("skipping landmark template %s: %s", path, exc)
        self._matcher: TemplateMatcher | None = None
        if templates:
            self._matcher = TemplateMatcher(
                templates,
                scales=self.scales,
                threshold=self.confidence_threshold,
                max_per_template=4,
                max_detections=32,
            )
        self.template_ids = tuple(sorted({t.label for t in templates}))

    @property
    def available(self) -> bool:
        return self._matcher is not None

    def detect(self, frame: Frame) -> list[LandmarkMatch]:
        if self._matcher is None:
            return []
        matches = self._matcher.match(frame.image)
        return [
            LandmarkMatch(
                landmark_id=match.label,
                bbox=match.bbox,
                confidence=match.confidence,
            )
            for match in matches
        ]


def build_token_detector(catalog: Catalog, profile: Profile) -> TemplateTokenDetector:
    """Factory used by the runtime to honour detection settings in a profile."""
    return TemplateTokenDetector.from_catalog(
        catalog,
        confidence_threshold=profile.confidence_threshold,
        scales=tuple(profile.detection_scales),
        roi=getattr(profile, "detection_roi", None),
        exclude_regions=getattr(profile, "exclude_regions", None),
        tracking=bool(getattr(profile, "tracking_enabled", False)),
        full_scan_interval=int(getattr(profile, "full_scan_interval", 8)),
    )


__all__ = [
    "LandmarkDetectorProtocol",
    "TemplateLandmarkDetector",
    "TemplateTokenDetector",
    "TokenDetector",
    "build_token_detector",
]
