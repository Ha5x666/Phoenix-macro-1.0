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


class _TokenTrack:
    def __init__(self, track_id: int, token_type: str, bbox: tuple[int, int, int, int], confidence: float, scale: float, *, status: str = "candidate", runner_up: str | None = None, runner_up_confidence: float = 0.0, margin: float | None = None) -> None:
        self.track_id = track_id
        self.token_type = token_type
        self.bbox = bbox
        self.confidence = confidence
        self.scale = scale
        self.missed = 0
        self.status = status
        self.confirm_count = 1
        self.pending_type: str | None = None
        self.pending_count = 0
        self.runner_up = runner_up
        self.runner_up_confidence = runner_up_confidence
        self.margin = margin
        self.last_frame = 0
        self.lost_frame: int | None = None

    @property
    def center(self) -> tuple[float, float]:
        x, y, w, h = self.bbox
        return (x + w / 2.0, y + h / 2.0)

    def to_observation(self, observed_at: float, *, status: str | None = None) -> Observation:
        return Observation(
            token_type=self.token_type,
            bbox=self.bbox,
            confidence=self.confidence,
            observed_at=float(observed_at),
            scale=self.scale,
            track_id=self.track_id,
            status=status or self.status,
            runner_up=self.runner_up,
            runner_up_confidence=float(self.runner_up_confidence or 0.0),
            margin=self.margin,
        )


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

    Supports explicit token filters, ROI/HUD exclusions, cached adaptive
    matching, cross-class ambiguity detection, multi-frame confirmation and
    stable tracking.  Observation statuses: candidate, confirmed, ambiguous
    and lost (lost observations are exposed separately and never selected by
    AI Gather).  Coordinates always stay in full-frame pixels.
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
        ambiguity_margin: float = 0.03,
        confirm_frames: int = 2,
        label_switch_frames: int = 2,
        lost_ttl_frames: int = 3,
    ) -> None:
        if int(full_scan_interval) < 1:
            raise ValueError("full_scan_interval must be >= 1")
        if int(search_margin_px) < 0:
            raise ValueError("search_margin_px must be non-negative")
        if not 0.0 <= float(track_threshold_margin) <= 0.5:
            raise ValueError("track_threshold_margin must be within 0..0.5")
        if int(max_missed_frames) < 0:
            raise ValueError("max_missed_frames must be non-negative")
        if int(confirm_frames) < 1 or int(label_switch_frames) < 1 or int(lost_ttl_frames) < 0:
            raise ValueError("frame confirmation values are invalid")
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
        self.ambiguity_margin = float(ambiguity_margin)
        self.confirm_frames = int(confirm_frames)
        self.label_switch_frames = int(label_switch_frames)
        self.lost_ttl_frames = int(lost_ttl_frames)
        self.load_errors: list[str] = []
        self.loaded_token_ids: tuple[str, ...] = tuple(sorted({template.label for template in templates}))
        self._matcher = TemplateMatcher(
            templates,
            scales=self.scales,
            threshold=self.confidence_threshold,
            max_per_template=max_per_template,
            max_detections=max_detections,
            ambiguity_margin=self.ambiguity_margin,
        )
        self._tracks: list[_TokenTrack] = []
        self._lost_tracks: list[_TokenTrack] = []
        self._next_track_id = 1
        self._frame_index = 0
        self.full_scans = 0
        self.tracked_matches = 0
        self._last_full_scan_frame = -10**9
        self.last_full_scan_ms = 0.0
        self.last_tracking_ms = 0.0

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
        token_ids: Sequence[str] | None = None,
        ambiguity_margin: float = 0.03,
        confirm_frames: int = 2,
        label_switch_frames: int = 2,
        lost_ttl_frames: int = 3,
        load_errors: list[str] | None = None,
    ) -> "TemplateTokenDetector":
        templates: list[ReferenceTemplate] = []
        errors: list[str] = list(load_errors or [])
        selected = list(token_ids) if token_ids is not None else list(catalog.token_order)
        for token_id in selected:
            if token_id not in catalog.tokens:
                errors.append(f"template '{token_id}': unknown token id")
                continue
            path = catalog.token_path(token_id)
            try:
                if not path.is_file():
                    raise TemplateLoadError("file does not exist")
                templates.append(load_reference_template(path, label=token_id))
            except Exception as exc:
                message = f"template '{token_id}' ({path.name}): {exc}"
                logger.warning("skipping %s", message)
                errors.append(message)
        if not templates:
            raise TemplateLoadError(
                "token catalog contains no loadable templates" + (f": {'; '.join(errors)}" if errors else "")
            )
        detector = cls(
            templates,
            confidence_threshold=confidence_threshold,
            scales=scales,
            roi=roi,
            exclude_regions=exclude_regions,
            tracking=tracking,
            full_scan_interval=full_scan_interval,
            max_per_template=max_per_template,
            ambiguity_margin=ambiguity_margin,
            confirm_frames=confirm_frames,
            label_switch_frames=label_switch_frames,
            lost_ttl_frames=lost_ttl_frames,
        )
        detector.load_errors = errors
        return detector

    @property
    def template_count(self) -> int:
        return len(self._matcher.labels)

    @property
    def threshold(self) -> float:
        return float(self._matcher.threshold)

    @property
    def tracks(self) -> tuple[_TokenTrack, ...]:
        return tuple(self._tracks)

    @property
    def lost_observations(self) -> list[Observation]:
        return [
            track.to_observation(0.0, status="lost")
            for track in self._lost_tracks
            if track.lost_frame is not None
        ]

    def reset_tracking(self) -> None:
        self._tracks.clear()
        self._lost_tracks.clear()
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
            if match.ambiguous:
                status = "ambiguous"
            elif self.confirm_frames <= 1 and not self.tracking:
                status = "confirmed"
            else:
                status = "candidate"
            observations.append(
                Observation(
                    token_type=match.label,
                    bbox=bbox,
                    confidence=match.confidence,
                    observed_at=timestamp,
                    scale=match.scale,
                    status=status,
                    runner_up=match.runner_up,
                    runner_up_confidence=match.runner_up_confidence,
                    margin=match.margin,
                )
            )
        return observations

    # ------------------------------------------------------------------ tracking / temporal states
    def _remember_lost(self, track: _TokenTrack) -> None:
        track.lost_frame = self._frame_index
        track.status = "lost"
        self._lost_tracks = [
            existing
            for existing in self._lost_tracks
            if existing.track_id != track.track_id
            and (existing.lost_frame is None or self._frame_index - existing.lost_frame <= self.lost_ttl_frames)
        ]
        if self.lost_ttl_frames > 0:
            self._lost_tracks.append(track)

    def _apply_observation(self, track: _TokenTrack, obs: Observation, frame_index: int) -> None:
        track.bbox = obs.bbox
        track.confidence = obs.confidence
        track.scale = obs.scale
        track.missed = 0
        track.last_frame = frame_index
        if obs.runner_up is not None:
            track.runner_up = obs.runner_up
            track.runner_up_confidence = obs.runner_up_confidence
            track.margin = obs.margin
        if obs.status == "ambiguous":
            track.status = "ambiguous"
            return
        if obs.token_type == track.token_type:
            track.pending_type = None
            track.pending_count = 0
            track.confirm_count += 1
            if track.confirm_count >= self.confirm_frames:
                track.status = "confirmed"
            elif track.status != "confirmed":
                track.status = "candidate"
            return
        # Different class at the same spatial track: do not switch the label
        # immediately; require repeated evidence for the new class.
        if track.pending_type == obs.token_type:
            track.pending_count += 1
        else:
            track.pending_type = obs.token_type
            track.pending_count = 1
        if track.pending_count >= self.label_switch_frames:
            logger.info(
                "track %s class switched %s -> %s after %s frames",
                track.track_id,
                track.token_type,
                obs.token_type,
                track.pending_count,
            )
            track.token_type = obs.token_type
            track.pending_type = None
            track.pending_count = 0
            track.confirm_count = 1
            track.status = "confirmed" if self.confirm_frames <= 1 else "candidate"
        else:
            track.status = "ambiguous"

    def _assign_tracks(self, observations: list[Observation]) -> list[Observation]:
        existing = self._tracks
        used: set[int] = set()
        tracks: list[_TokenTrack] = []
        matched_obs: list[Observation | None] = [None] * len(observations)
        for obs_index, obs in enumerate(observations):
            best_index = -1
            best_score = math.inf
            ox, oy = obs.center
            for track_index, track in enumerate(existing):
                if track_index in used:
                    continue
                tx, ty = track.center
                distance = math.hypot(tx - ox, ty - oy)
                if distance > 120.0:
                    continue
                score = distance - (15.0 if track.token_type == obs.token_type else 0.0)
                if score < best_score:
                    best_score = score
                    best_index = track_index
            if best_index >= 0:
                used.add(best_index)
                track = existing[best_index]
                self._apply_observation(track, obs, self._frame_index)
                tracks.append(track)
                matched_obs[obs_index] = track.to_observation(obs.observed_at)
            else:
                initial_status = "ambiguous" if obs.status == "ambiguous" else (
                    "confirmed" if self.confirm_frames <= 1 else "candidate"
                )
                track = _TokenTrack(
                    track_id=self._next_track_id,
                    token_type=obs.token_type,
                    bbox=obs.bbox,
                    confidence=obs.confidence,
                    scale=obs.scale,
                    status=initial_status,
                    runner_up=obs.runner_up,
                    runner_up_confidence=obs.runner_up_confidence,
                    margin=obs.margin,
                )
                track.last_frame = self._frame_index
                self._next_track_id += 1
                tracks.append(track)
                matched_obs[obs_index] = track.to_observation(obs.observed_at)
        for index, track in enumerate(existing):
            if index not in used:
                self._remember_lost(track)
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
                else:
                    self._remember_lost(track)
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
                else:
                    self._remember_lost(track)
                continue
            track.bbox = raw.bbox
            track.confidence = raw.confidence
            track.scale = raw.scale
            track.missed = 0
            track.last_frame = self._frame_index
            if track.status == "candidate":
                track.confirm_count += 1
                if track.confirm_count >= self.confirm_frames:
                    track.status = "confirmed"
            kept.append(track)
            self.tracked_matches += 1
            observations.append(track.to_observation(timestamp))
        self._tracks = kept
        return observations

    # ------------------------------------------------------------------ public API
    def detect(self, frame: Frame) -> list[Observation]:
        self._frame_index += 1
        self._lost_tracks = [
            track
            for track in self._lost_tracks
            if track.lost_frame is not None and self._frame_index - track.lost_frame <= self.lost_ttl_frames
        ]
        started = time.perf_counter()
        if not self.tracking:
            observations = self._full_scan(frame)
            self.last_full_scan_ms = (time.perf_counter() - started) * 1000.0
            self.last_tracking_ms = 0.0
            return observations
        due_scan = (
            not self._tracks
            or self._frame_index == 1
            or self._frame_index - self._last_full_scan_frame >= self.full_scan_interval
        )
        if due_scan:
            self._last_full_scan_frame = self._frame_index
            self.full_scans += 1
            observations = self._assign_tracks(self._full_scan(frame))
            self.last_full_scan_ms = (time.perf_counter() - started) * 1000.0
            self.last_tracking_ms = 0.0
            return observations
        observations = self._track_frame(frame)
        self.last_tracking_ms = (time.perf_counter() - started) * 1000.0
        self.last_full_scan_ms = 0.0
        return observations


class EmptyTokenDetector:
    """Detector used when the selected token filter leaves no templates."""

    def __init__(self, *, confidence_threshold: float = 0.90, load_errors: Sequence[str] | None = None, loaded_token_ids: Sequence[str] = ()) -> None:
        self.confidence_threshold = float(confidence_threshold)
        self.load_errors = list(load_errors or [])
        self.loaded_token_ids = tuple(loaded_token_ids)
        self.tracks: tuple[Any, ...] = ()
        self._frame_index = 0

    @property
    def template_count(self) -> int:
        return 0

    @property
    def threshold(self) -> float:
        return self.confidence_threshold

    @property
    def lost_observations(self) -> list[Observation]:
        return []

    def reset_tracking(self) -> None:
        self._frame_index = 0

    def detect(self, frame: Frame) -> list[Observation]:
        self._frame_index += 1
        return []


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


def selected_token_ids(catalog: Catalog, profile: Profile) -> list[str]:
    """Resolve the profile token filter: all enabled tokens or one diagnostic token."""
    mode = getattr(profile, "token_filter_mode", "all")
    filter_id = getattr(profile, "token_filter_id", None)
    enabled = [setting.token_type for setting in profile.tokens if setting.enabled and setting.token_type in catalog.tokens]
    if mode == "single":
        if filter_id and filter_id in catalog.tokens:
            # Single-token diagnostics deliberately allow inspecting that token
            # even if it is disabled in the priority table.
            return [filter_id]
        return []
    return enabled


def build_token_detector(catalog: Catalog, profile: Profile) -> Any:
    """Factory used by the runtime to honour detection settings in a profile."""
    token_ids = selected_token_ids(catalog, profile)
    if not token_ids:
        return EmptyTokenDetector(
            confidence_threshold=profile.confidence_threshold,
            load_errors=[f"token filter '{getattr(profile, 'token_filter_mode', 'all')}' selected no loadable tokens"],
            loaded_token_ids=(),
        )
    try:
        return TemplateTokenDetector.from_catalog(
            catalog,
            confidence_threshold=profile.confidence_threshold,
            scales=tuple(profile.detection_scales),
            roi=getattr(profile, "detection_roi", None),
            exclude_regions=getattr(profile, "exclude_regions", None),
            tracking=bool(getattr(profile, "tracking_enabled", True)),
            full_scan_interval=int(getattr(profile, "full_scan_interval", 10)),
            token_ids=token_ids,
            ambiguity_margin=float(getattr(profile, "ambiguity_margin", 0.03)),
            confirm_frames=int(getattr(profile, "confirm_frames", 2)),
            label_switch_frames=int(getattr(profile, "label_switch_frames", 2)),
            lost_ttl_frames=int(getattr(profile, "lost_ttl_frames", 3)),
        )
    except TemplateLoadError as exc:
        logger.warning("token detector has no usable templates: %s", exc)
        return EmptyTokenDetector(
            confidence_threshold=profile.confidence_threshold,
            load_errors=[str(exc)],
            loaded_token_ids=(),
        )


__all__ = [
    "EmptyTokenDetector",
    "LandmarkDetectorProtocol",
    "TemplateLandmarkDetector",
    "TemplateTokenDetector",
    "TokenDetector",
    "build_token_detector",
    "selected_token_ids",
]
