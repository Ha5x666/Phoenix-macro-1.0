"""Computer vision package."""

from .annotate import annotate_frame
from .detectors import (
    LandmarkDetectorProtocol,
    TemplateLandmarkDetector,
    TemplateTokenDetector,
    TokenDetector,
    build_token_detector,
)
from .matcher import (
    ReferenceTemplate,
    TemplateMatcher,
    load_reference_template,
)
from .models import (
    LandmarkMatch,
    Observation,
    RawMatch,
    TemplateLoadError,
    VisionError,
)

__all__ = [
    "LandmarkDetectorProtocol",
    "LandmarkMatch",
    "Observation",
    "RawMatch",
    "ReferenceTemplate",
    "TemplateLandmarkDetector",
    "TemplateLoadError",
    "TemplateMatcher",
    "TemplateTokenDetector",
    "TokenDetector",
    "VisionError",
    "annotate_frame",
    "build_token_detector",
    "load_reference_template",
]
