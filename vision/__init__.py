"""Computer vision package."""

from .annotate import annotate_frame, status_color_bgr
from .annotation import AnnotationFrame, AnnotationSession
from .detectors import (
    EmptyTokenDetector,
    LandmarkDetectorProtocol,
    TemplateLandmarkDetector,
    TemplateTokenDetector,
    TokenDetector,
    build_token_detector,
    selected_token_ids,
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
    CLASSIFICATION_STATUSES,
    LandmarkMatch,
    Observation,
    RawMatch,
    TemplateLoadError,
    VisionError,
)

__all__ = [
    "AnnotationFrame",
    "AnnotationSession",
    "CLASSIFICATION_STATUSES",
    "DiagnosticRecorder",
    "EmptyTokenDetector",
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
    "selected_token_ids",
    "status_color_bgr",
    "build_token_detector",
    "evaluate_annotation_file",
    "evaluate_detector",
    "load_annotation_file",
    "load_reference_template",
    "save_frame_snapshot",
]
