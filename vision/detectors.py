"""Token and landmark detectors built on :class:`TemplateMatcher`."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Protocol, runtime_checkable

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


class TemplateTokenDetector:
    """Recognise catalogued token/effect templates on a frame."""

    def __init__(
        self,
        templates: list[ReferenceTemplate],
        *,
        confidence_threshold: float = 0.90,
        scales: tuple[float, ...] = (0.75, 1.0),
        max_per_template: int = 2,
        max_detections: int = 128,
    ) -> None:
        self.confidence_threshold = float(confidence_threshold)
        self.scales = tuple(scales)
        self._matcher = TemplateMatcher(
            templates,
            scales=self.scales,
            threshold=self.confidence_threshold,
            max_per_template=max_per_template,
            max_detections=max_detections,
        )

    @classmethod
    def from_catalog(
        cls,
        catalog: Catalog,
        *,
        confidence_threshold: float = 0.85,
        scales: tuple[float, ...] = (0.75, 1.0),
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
        )

    @property
    def template_count(self) -> int:
        return len(self._matcher.labels)

    @property
    def threshold(self) -> float:
        return float(self._matcher.threshold)

    def detect(self, frame: Frame) -> list[Observation]:
        timestamp = float(frame.timestamp) if frame.timestamp is not None else time.monotonic()
        matches = self._matcher.match(frame.image)
        return [
            Observation(
                token_type=match.label,
                bbox=match.bbox,
                confidence=match.confidence,
                observed_at=timestamp,
                scale=match.scale,
            )
            for match in matches
        ]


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
    )


__all__ = [
    "LandmarkDetectorProtocol",
    "TemplateLandmarkDetector",
    "TemplateTokenDetector",
    "TokenDetector",
    "build_token_detector",
]
