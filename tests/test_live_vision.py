from __future__ import annotations

import sys
import time

import pytest

from capture import WindowInfo, format_region, list_windows
from config import Catalog, ConfigError
from engine import LiveVisionSession, LiveVisionSnapshot
from engine.live_vision import live_vision_sends_input as direct_flag
from tests.helpers import (
    ScriptedCapture,
    ScriptedDetector,
    catalog_with_fields,
    make_frame,
    make_observation,
    profile_for,
    simple_field,
)


def _setup(catalog: Catalog, **priorities):
    small = catalog_with_fields(
        catalog,
        [simple_field("test_field", routes=())],
        token_ids=["focus", "red_bomb", "blue_bomb"],
    )
    profile = profile_for(small, field_id="test_field", priorities=priorities or None)
    return small, profile


def test_live_vision_process_once_detects_and_proposes_priority_target_without_input(catalog: Catalog) -> None:
    small, profile = _setup(
        catalog,
        focus=(True, 50),
        red_bomb=(True, 90),
        blue_bomb=(False, 100),
    )
    observations = [
        make_observation("focus", 200, 160, confidence=0.96),
        make_observation("red_bomb", 420, 180, confidence=0.93),
        make_observation("blue_bomb", 320, 120, confidence=0.99),
    ]
    received: list[LiveVisionSnapshot] = []
    session = LiveVisionSession(
        catalog=small,
        profile=profile,
        capture=ScriptedCapture(lambda: make_frame(fill=25)),
        detector=ScriptedDetector([observations]),
        on_snapshot=received.append,
    )
    assert not hasattr(session, "controller")
    snapshot = session.process_once(now=12.5)
    assert isinstance(snapshot, LiveVisionSnapshot)
    assert snapshot.capture_ok and snapshot.error is None
    assert snapshot.frame_index == 1
    assert snapshot.frame is not None and snapshot.frame.timestamp == 12.5
    assert {obs.token_type for obs in snapshot.observations} == {"focus", "red_bomb", "blue_bomb"}
    assert snapshot.proposed is not None
    assert snapshot.proposed.token_type == "red_bomb"  # disabled higher-priority blue_bomb is ignored
    assert snapshot.proposed.priority == 90
    assert received == [snapshot]
    assert session.last_snapshot is snapshot and session.last_error is None
    assert direct_flag() is False


def test_live_vision_respects_confidence_threshold(catalog: Catalog) -> None:
    small, profile = _setup(catalog, focus=(True, 50), red_bomb=(True, 90))
    profile.confidence_threshold = 0.95
    session = LiveVisionSession(
        catalog=small,
        profile=profile,
        capture=ScriptedCapture([make_frame()]),
        detector=ScriptedDetector([[make_observation("red_bomb", 300, 180, confidence=0.90)]]),
    )
    snapshot = session.process_once(now=1.0)
    assert snapshot.capture_ok and len(snapshot.observations) == 1
    assert snapshot.proposed is None  # selector filters by confidence threshold


def test_live_vision_reports_capture_unavailable_without_raising(catalog: Catalog) -> None:
    small, profile = _setup(catalog)
    errors: list[tuple[str, str]] = []
    session = LiveVisionSession(
        catalog=small,
        profile=profile,
        capture=ScriptedCapture([make_frame()], available=False),
        detector=ScriptedDetector([[]]),
        on_error=lambda code, detail: errors.append((code, detail)),
    )
    snapshot = session.process_once(now=2.0)
    assert snapshot.capture_ok is False
    assert snapshot.frame is None and snapshot.proposed is None
    assert snapshot.error_code == "capture_unavailable"
    assert snapshot.error == "capture source is unavailable"
    assert errors == [("capture_unavailable", "capture source is unavailable")]
    assert session.last_error == snapshot.error
    assert session.last_error_code == "capture_unavailable"


def test_live_vision_reports_detector_error_as_capture_failure(catalog: Catalog) -> None:
    small, profile = _setup(catalog)

    class BrokenDetector:
        def detect(self, frame):
            raise RuntimeError("detector exploded")

    errors: list[tuple[str, str]] = []
    session = LiveVisionSession(
        catalog=small,
        profile=profile,
        capture=ScriptedCapture([make_frame()]),
        detector=BrokenDetector(),
        on_error=lambda code, detail: errors.append((code, detail)),
    )
    snapshot = session.process_once(now=3.0)
    assert snapshot.capture_ok is False
    assert snapshot.error_code == "vision_error"
    assert "detector exploded" in (snapshot.error or "")
    assert errors and errors[0][0] == "vision_error" and "detector exploded" in errors[0][1]


def test_live_vision_background_thread_start_and_stop(catalog: Catalog) -> None:
    small, profile = _setup(catalog, red_bomb=(True, 80), focus=(True, 50))
    observations = [make_observation("red_bomb", 400, 200, confidence=0.95)]
    snapshots: list[LiveVisionSnapshot] = []
    session = LiveVisionSession(
        catalog=small,
        profile=profile,
        capture=ScriptedCapture(lambda: make_frame(fill=20)),
        detector=ScriptedDetector([observations]),
        frame_interval_s=0.005,
        on_snapshot=snapshots.append,
    )
    try:
        session.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(snapshots) < 3:
            time.sleep(0.01)
        assert session.is_running
        assert len(snapshots) >= 3
        assert all(s.capture_ok and s.proposed and s.proposed.token_type == "red_bomb" for s in snapshots)
        session.stop()
        assert not session.is_running
        count = len(snapshots)
        time.sleep(0.03)
        assert len(snapshots) == count  # no callbacks after stop
    finally:
        session.close()
    with pytest.raises(RuntimeError, match="закрыта"):
        session.start()


def test_live_vision_background_thread_stops_on_capture_failure(catalog: Catalog) -> None:
    small, profile = _setup(catalog)
    snapshots: list[LiveVisionSnapshot] = []
    errors: list[tuple[str, str]] = []
    session = LiveVisionSession(
        catalog=small,
        profile=profile,
        capture=ScriptedCapture([make_frame()], available=False),
        detector=ScriptedDetector([[]]),
        frame_interval_s=0.01,
        on_snapshot=snapshots.append,
        on_error=lambda code, detail: errors.append((code, detail)),
    )
    try:
        session.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and session.is_running:
            time.sleep(0.01)
        assert not session.is_running
        assert errors and errors[0][0] == "capture_unavailable"
    finally:
        session.close()


def test_live_vision_capture_grab_exception_uses_capture_error_code(catalog: Catalog) -> None:
    small, profile = _setup(catalog)

    class BrokenCapture:
        def is_available(self):
            return True

        def grab(self):
            raise RuntimeError("grab failed")

        def close(self):
            pass

    errors: list[tuple[str, str]] = []
    session = LiveVisionSession(
        catalog=small,
        profile=profile,
        capture=BrokenCapture(),
        detector=ScriptedDetector([[]]),
        on_error=lambda code, detail: errors.append((code, detail)),
    )
    snapshot = session.process_once(now=4.0)
    assert snapshot.capture_ok is False
    assert snapshot.error_code == "capture_error"
    assert "grab failed" in (snapshot.error or "")
    assert errors and errors[0][0] == "capture_error"


def test_live_vision_validates_inputs(catalog: Catalog) -> None:
    small, profile = _setup(catalog)
    with pytest.raises(ValueError, match="frame_interval_s"):
        LiveVisionSession(catalog=small, profile=profile, capture=ScriptedCapture([make_frame()]), frame_interval_s=0)
    bad = profile.copy()
    bad.field_id = "unknown"
    with pytest.raises(ConfigError):
        LiveVisionSession(catalog=small, profile=bad, capture=ScriptedCapture([make_frame()]))


def test_window_info_helpers_and_enumeration_shape() -> None:
    info = WindowInfo(title="Roblox Player", hwnd=123, left=10, top=20, width=800, height=600, owner="Roblox")
    assert info.region == (10, 20, 800, 600)
    label = info.display_label()
    assert "Roblox Player" in label and "800x600" in label and "10,20" in label
    assert format_region(info.region) == "10,20,800,600"
    data = info.to_dict()
    assert data["title"] == "Roblox Player" and data["hwnd"] == 123 and data["width"] == 800
    plain = WindowInfo("Game", 1, 0, 0, 100, 100)
    assert plain.display_label().startswith("Game")
    windows = list_windows()
    assert isinstance(windows, list)
    for window in windows:
        assert isinstance(window, WindowInfo)
        assert window.width >= 80 and window.height >= 60
        assert window.title.strip()
    if sys.platform not in ("win32", "darwin"):
        assert windows == []
