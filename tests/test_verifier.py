from __future__ import annotations

import cv2
import numpy as np
import pytest

from config import Catalog
from gather import FrameChangeVerifier, VerificationResult
from vision import Observation
from tests.helpers import make_observation, paste_token, textured_background


def _target(bbox=(100, 80, 112, 112), token_type="blue_bomb") -> Observation:
    return Observation(token_type, bbox, 0.99, 1.0)


def test_disappearance_alone_is_not_confirmed(catalog: Catalog) -> None:
    background = textured_background()
    before = background.copy()
    paste_token(before, catalog.token_path("blue_bomb"), 100, 80, scale=0.75)
    target = _target((100, 80, 112, 112), "blue_bomb")
    verifier = FrameChangeVerifier(min_scene_change=0.015)
    result = verifier.verify(before, background.copy(), target, [])
    assert isinstance(result, VerificationResult)
    assert result.confirmed is False
    assert result.reason == "disappeared_without_observable_change"
    assert result.target_still_present is False
    assert result.scene_change < 0.001


def test_disappearance_plus_observable_scene_change_is_confirmed(catalog: Catalog) -> None:
    background = textured_background()
    before = background.copy()
    paste_token(before, catalog.token_path("blue_bomb"), 100, 80, scale=0.75)
    after = background.copy()
    after[:, 400:640] = np.clip(after[:, 400:640].astype(np.int16) + 90, 0, 255).astype(np.uint8)
    target = _target()
    verifier = FrameChangeVerifier(min_scene_change=0.015)
    result = verifier.verify(before, after, target, [])
    assert result.confirmed is True
    assert result.reason == "target_disappeared_and_scene_changed"
    assert result.scene_change >= 0.015
    assert result.target_still_present is False


def test_token_still_visible_is_not_confirmed_even_with_scene_change(catalog: Catalog) -> None:
    background = textured_background()
    before = background.copy()
    paste_token(before, catalog.token_path("blue_bomb"), 100, 80, scale=0.75)
    after = background.copy()
    paste_token(after, catalog.token_path("blue_bomb"), 100, 80, scale=0.75)
    after[:, 400:640] = 255
    target = _target()
    still_there = make_observation("blue_bomb", 100 + 56, 80 + 56, width=112, height=112, confidence=0.97)
    verifier = FrameChangeVerifier(min_scene_change=0.015)
    result = verifier.verify(before, after, target, [still_there])
    assert result.confirmed is False
    assert result.target_still_present is True
    assert result.reason == "target_still_visible"


def test_nearby_matching_observation_counts_as_still_present() -> None:
    verifier = FrameChangeVerifier()
    target = _target()
    near = make_observation("blue_bomb", 156 + 12, 136 + 10, width=112, height=112)
    before = np.zeros((360, 640, 3), dtype=np.uint8)
    after = np.full((360, 640, 3), 200, dtype=np.uint8)
    result = verifier.verify(before, after, target, [near])
    assert result.confirmed is False and result.target_still_present is True
    other_type = make_observation("red_bomb", 156, 136, width=112, height=112)
    result_other = verifier.verify(before, after, target, [other_type])
    assert result_other.target_still_present is False
    assert result_other.confirmed is True


def test_change_only_inside_target_bbox_does_not_confirm() -> None:
    before = np.zeros((360, 640, 3), dtype=np.uint8)
    after = before.copy()
    after[80:192, 100:212] = 255  # change only where the target used to be
    target = _target()
    result = FrameChangeVerifier(min_scene_change=0.001).verify(before, after, target, [])
    assert result.scene_change == 0.0
    assert result.confirmed is False


def test_threshold_boundary_and_result_serialization() -> None:
    before = np.zeros((360, 640, 3), dtype=np.uint8)
    after = np.zeros((360, 640, 3), dtype=np.uint8)
    after[:, 300:640] = 255
    target = _target()
    verifier = FrameChangeVerifier(min_scene_change=0.7)
    result = verifier.verify(before, after, target, [])
    # Roughly 0.57 of pixels outside the target bbox change by 1.0 -> below 0.7.
    assert result.confirmed is False
    data = result.to_dict()
    assert set(data) == {"confirmed", "reason", "scene_change", "target_still_present"}
    low_threshold = FrameChangeVerifier(min_scene_change=0.5).verify(before, after, target, [])
    assert low_threshold.confirmed is True


def test_resized_after_frame_is_handled() -> None:
    before = np.zeros((180, 320, 3), dtype=np.uint8)
    after = np.full((90, 160, 3), 255, dtype=np.uint8)
    target = _target((20, 20, 60, 60))
    result = FrameChangeVerifier(min_scene_change=0.05).verify(before, after, target, [])
    assert result.confirmed is True


def test_target_covering_whole_frame_leaves_no_scene_area() -> None:
    before = np.zeros((100, 100, 3), dtype=np.uint8)
    after = np.full((100, 100, 3), 255, dtype=np.uint8)
    target = Observation("blue_bomb", (0, 0, 100, 100), 0.99, 1.0)
    result = FrameChangeVerifier(min_scene_change=0.01).verify(before, after, target, [])
    assert result.scene_change == 0.0 and result.confirmed is False


def test_missing_frame_and_invalid_parameters() -> None:
    target = _target()
    result = FrameChangeVerifier().verify(None, None, target, [])  # type: ignore[arg-type]
    assert result.confirmed is False and result.reason == "missing_frame"
    with pytest.raises(ValueError):
        FrameChangeVerifier(min_scene_change=-0.1)
    with pytest.raises(ValueError):
        FrameChangeVerifier(min_scene_change=1.1)
    with pytest.raises(ValueError):
        FrameChangeVerifier(bbox_margin_px=-1)
