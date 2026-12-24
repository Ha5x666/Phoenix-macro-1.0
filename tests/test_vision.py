from __future__ import annotations

import shutil
from pathlib import Path

import cv2
import numpy as np
import pytest

from capture.models import Frame
from config import Catalog
from vision import (
    Observation,
    ReferenceTemplate,
    TemplateLandmarkDetector,
    TemplateLoadError,
    TemplateMatcher,
    TemplateTokenDetector,
    annotate_frame,
    load_reference_template,
)
from tests.helpers import paste_token, textured_background, write_test_image


def _matcher_for(paths: list[Path], **kwargs) -> TemplateMatcher:
    templates = [load_reference_template(path, label=path.stem) for path in paths]
    defaults = dict(scales=(0.75, 1.0), threshold=0.93)
    defaults.update(kwargs)
    return TemplateMatcher(templates, **defaults)


def test_detects_token_with_correct_type_position_and_confidence(catalog: Catalog) -> None:
    image = textured_background()
    bbox = paste_token(image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    matcher = _matcher_for([catalog.token_path("blue_bomb")])
    matches = matcher.match(image)
    assert len(matches) == 1
    match = matches[0]
    assert match.label == "blue_bomb"
    assert match.confidence > 0.97
    assert match.bbox == (120, 80, 112, 112)
    assert bbox == (120, 80, 112, 112)


def test_multiscale_matching_finds_same_token_at_two_rendered_sizes(catalog: Catalog) -> None:
    image = textured_background()
    paste_token(image, catalog.token_path("blue_bomb"), 40, 110, scale=0.75)
    paste_token(image, catalog.token_path("blue_bomb"), 390, 40, scale=1.0)
    matcher = _matcher_for([catalog.token_path("blue_bomb")], scales=(0.75, 1.0))
    matches = matcher.match(image)
    assert len(matches) == 2
    sizes = sorted((m.bbox[2], m.bbox[3]) for m in matches)
    assert sizes == [(112, 112), (150, 150)]
    assert all(m.label == "blue_bomb" and m.confidence > 0.96 for m in matches)


def test_multiple_instances_of_same_template_are_not_suppressed(catalog: Catalog) -> None:
    image = textured_background()
    paste_token(image, catalog.token_path("red_bomb"), 30, 40, scale=0.75)
    paste_token(image, catalog.token_path("red_bomb"), 380, 150, scale=0.75)
    matcher = _matcher_for([catalog.token_path("red_bomb")])
    matches = matcher.match(image)
    assert len(matches) == 2
    centres = sorted((m.bbox[0], m.bbox[1]) for m in matches)
    assert centres == [(30, 40), (380, 150)]


def test_no_false_positives_on_background_without_tokens(catalog: Catalog) -> None:
    image = textured_background()
    matcher = _matcher_for(
        [catalog.token_path("blue_bomb"), catalog.token_path("red_bomb"), catalog.token_path("pollen_mark")],
        threshold=0.93,
    )
    assert matcher.match(image) == []


def test_threshold_filters_low_confidence(catalog: Catalog) -> None:
    image = textured_background()
    paste_token(image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    high = _matcher_for([catalog.token_path("blue_bomb")], threshold=0.9999)
    low = _matcher_for([catalog.token_path("blue_bomb")], threshold=0.90)
    high_matches = high.match(image)
    low_matches = low.match(image)
    assert len(low_matches) == 1 and low_matches[0].confidence >= 0.90
    assert all(m.confidence >= 0.9999 for m in high_matches)
    # 1.0 is never guaranteed, but an impossible threshold must simply reject everything.
    impossible = _matcher_for([catalog.token_path("blue_bomb")], threshold=1.0)
    assert impossible.match(image) == [] or all(m.confidence >= 1.0 for m in impossible.match(image))


def test_overlapping_detections_are_nms_suppressed(catalog: Catalog) -> None:
    image = textured_background()
    # Two different icons overlap heavily; only the best-scoring box should survive.
    paste_token(image, catalog.token_path("blue_bomb"), 100, 80, scale=0.75)
    paste_token(image, catalog.token_path("red_bomb"), 112, 92, scale=0.75)
    matcher = _matcher_for(
        [catalog.token_path("blue_bomb"), catalog.token_path("red_bomb")],
        threshold=0.86,
        nms_iou=0.3,
    )
    matches = matcher.match(image)
    assert len(matches) == 1
    assert matches[0].label in {"blue_bomb", "red_bomb"}


def test_alpha_mask_ignores_transparent_template_background(catalog: Catalog) -> None:
    # precise_mark has transparent padding/edges; detection must use alpha mask.
    image = textured_background()
    paste_token(image, catalog.token_path("precise_mark"), 200, 100, scale=1.0)
    matcher = _matcher_for([catalog.token_path("precise_mark")], threshold=0.90)
    matches = matcher.match(image)
    assert len(matches) == 1
    assert matches[0].label == "precise_mark"
    assert matches[0].confidence > 0.93
    x, y, w, h = matches[0].bbox
    assert 200 <= x + w / 2 <= 200 + 57
    assert 100 <= y + h / 2 <= 100 + 57


def test_template_token_detector_from_entire_catalog(catalog: Catalog) -> None:
    image = textured_background()
    paste_token(image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    detector = TemplateTokenDetector.from_catalog(catalog, confidence_threshold=0.93, scales=(0.75,))
    assert len(detector._matcher.labels) == len(catalog.token_order)
    frame = Frame(image=image, timestamp=123.5)
    observations = detector.detect(frame)
    blue = [o for o in observations if o.token_type == "blue_bomb"]
    assert len(blue) == 1
    assert blue[0].observed_at == 123.5
    assert blue[0].confidence > 0.97
    assert blue[0].bbox == (120, 80, 112, 112)
    # A token rendered at 0.75 scale should not need any other scale for this check.
    assert all(o.confidence >= 0.93 for o in observations)


def test_landmark_detector_reads_templates_without_core_changes(catalog: Catalog, tmp_path: Path) -> None:
    landmarks_dir = tmp_path / "landmarks"
    landmarks_dir.mkdir()
    shutil.copyfile(catalog.token_path("focus"), landmarks_dir / "arrival_gate.png")
    image = textured_background()
    paste_token(image, catalog.token_path("focus"), 240, 120, scale=1.0)
    detector = TemplateLandmarkDetector(landmarks_dir, confidence_threshold=0.90, scales=(1.0,))
    assert detector.available
    assert detector.template_ids == ("arrival_gate",)
    matches = detector.detect(Frame(image=image, timestamp=1.0))
    assert len(matches) == 1
    assert matches[0].landmark_id == "arrival_gate"
    assert matches[0].confidence > 0.95
    # Empty/missing landmark directory is not an error; it simply yields no landmarks.
    empty = TemplateLandmarkDetector(tmp_path / "does_not_exist")
    assert not empty.available
    assert empty.detect(Frame(image=image, timestamp=1.0)) == []


def test_template_load_errors_and_missing_file(tmp_path: Path) -> None:
    with pytest.raises(TemplateLoadError):
        load_reference_template(tmp_path / "missing.png")
    tiny = np.zeros((2, 2, 4), dtype=np.uint8)
    tiny_path = tmp_path / "tiny.png"
    assert write_test_image(tiny_path, tiny)
    with pytest.raises(TemplateLoadError):
        load_reference_template(tiny_path)
    fully_transparent = np.zeros((32, 32, 4), dtype=np.uint8)
    transparent_path = tmp_path / "transparent.png"
    assert write_test_image(transparent_path, fully_transparent)
    with pytest.raises(TemplateLoadError, match="no visible area"):
        load_reference_template(transparent_path)
    with pytest.raises(TemplateLoadError):
        TemplateMatcher([])


def test_annotate_frame_returns_copy_and_draws(catalog: Catalog) -> None:
    image = np.zeros((120, 200, 3), dtype=np.uint8)
    obs = Observation("blue_bomb", (20, 30, 40, 50), 0.91, 5.0)
    annotated = annotate_frame(image, [obs])
    assert annotated is not image
    assert annotated.shape == image.shape
    assert int(np.abs(annotated.astype(int) - image.astype(int)).sum()) > 0
    assert int(image.sum()) == 0


def test_matcher_rejects_invalid_frame_shapes(catalog: Catalog) -> None:
    matcher = _matcher_for([catalog.token_path("blue_bomb")])
    with pytest.raises(ValueError):
        matcher.match(np.zeros((10, 10), dtype=np.uint8))
    with pytest.raises(ValueError):
        matcher.match(np.zeros((10, 10, 3), dtype=np.float32))
    with pytest.raises(ValueError):
        TemplateMatcher([load_reference_template(catalog.token_path("blue_bomb"))], scales=())
