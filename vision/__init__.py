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
from .diagnostics import DiagnosticRecorder, save_frame_snapshot
from .evaluation import (
    EvaluationImage,
    EvaluationReport,
    GroundTruthObject,
    evaluate_annotation_file,
    evaluate_detector,
    load_annotation_file,
)
from .metrics import VisionMetricsSnapshot, VisionMetricsTracker
from .models import (
    LandmarkMatch,
    Observation,
    RawMatch,
    TemplateLoadError,
    VisionError,
)

__all__ = [
    "DiagnosticRecorder",
    "EvaluationImage",
    "EvaluationReport",
    "GroundTruthObject",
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
    "VisionMetricsSnapshot",
    "VisionMetricsTracker",
    "annotate_frame",
    "build_token_detector",
    "evaluate_annotation_file",
    "evaluate_detector",
    "load_annotation_file",
    "load_reference_template",
    "save_frame_snapshot",
]
