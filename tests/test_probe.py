from __future__ import annotations

from pathlib import Path

import pytest

from config import Catalog
from engine.probe import ProbeResult, run_probe
from tests.helpers import (
    MutableFocusMonitor,
    ScriptedCapture,
    ScriptedDetector,
    SimClock,
    make_frame,
    make_observation,
)
from vision.image_io import imread


class _SequenceFocus(MutableFocusMonitor):
    def __init__(self, values: list[bool]) -> None:
        super().__init__(True)
        self._values = list(values)
        self._index = 0

    def has_focus(self) -> bool:
        value = self._values[min(self._index, len(self._values) - 1)]
        self._index += 1
        return value


def test_probe_captures_detects_and_saves_annotated_snapshot_without_input(catalog: Catalog, tmp_path: Path) -> None:
    clock = SimClock(0.0)
    frames = [make_frame(fill=10), make_frame(fill=20), make_frame(fill=30)]
    capture = ScriptedCapture(frames, clock=clock)
    focus_obs = make_observation("focus", 200, 120, confidence=0.95)
    red_obs = make_observation("red_bomb", 400, 200, confidence=0.91)
    detector = ScriptedDetector([[focus_obs], [], [red_obs, focus_obs]])
    output: list[str] = []
    snapshot = tmp_path / "sub" / "probe_snapshot"

    result = run_probe(
        catalog=catalog,
        profile=catalog.default_profile(),
        capture=capture,
        detector=detector,
        focus_monitor=MutableFocusMonitor(True),
        duration_s=0.05,
        frame_interval_s=0.02,
        snapshot_path=snapshot,
        clock=clock,
        sleep_fn=clock.advance,
        output=output.append,
    )
    assert isinstance(result, ProbeResult)
    assert result.frames == 3
    assert result.frames_with_detections == 2
    assert result.total_detections == 3
    assert result.unique_tokens == {"focus": 2, "red_bomb": 1}
    assert result.focus_lost is False and result.error is None
    assert result.snapshot_path == str(snapshot.with_suffix(".png"))
    saved = imread(result.snapshot_path)
    assert saved is not None and saved.shape == (360, 640, 3)
    # Annotated image must differ from the plain captured frame.
    assert int(saved.astype("int32").sum()) != int(frames[2].image.astype("int32").sum())
    assert any("detected" in line for line in output)
    assert any("no recognised tokens" in line for line in output)
    assert capture.grabs == 3
    # No controller is involved in probe by design.
    assert not hasattr(result, "controller")


def test_probe_stops_when_focus_is_lost(catalog: Catalog, tmp_path: Path) -> None:
    clock = SimClock(0.0)
    capture = ScriptedCapture([make_frame(fill=15), make_frame(fill=25)], clock=clock)
    focus = _SequenceFocus([True, False])  # focused for frame 1, lost before frame 2
    output: list[str] = []
    result = run_probe(
        catalog=catalog,
        profile=catalog.default_profile(),
        capture=capture,
        detector=ScriptedDetector([[]]),
        focus_monitor=focus,
        duration_s=1.0,
        frame_interval_s=0.02,
        snapshot_path=tmp_path / "lost.png",
        clock=clock,
        sleep_fn=clock.advance,
        output=output.append,
    )
    assert result.frames == 1
    assert result.focus_lost is True
    assert result.error is None
    assert any("FOCUS LOST" in line for line in output)
    # Even without detections, a snapshot of the captured frame is written when requested.
    assert result.snapshot_path is not None and Path(result.snapshot_path).is_file()


def test_probe_reports_capture_unavailable_without_raising(catalog: Catalog) -> None:
    clock = SimClock(0.0)
    capture = ScriptedCapture([make_frame()], clock=clock, available=False)
    output: list[str] = []
    result = run_probe(
        catalog=catalog,
        profile=catalog.default_profile(),
        capture=capture,
        detector=ScriptedDetector([[]]),
        focus_monitor=MutableFocusMonitor(True),
        duration_s=0.5,
        frame_interval_s=0.01,
        clock=clock,
        sleep_fn=clock.advance,
        output=output.append,
    )
    assert result.frames == 0
    assert result.error is not None and "unavailable" in result.error
    assert any("CAPTURE UNAVAILABLE" in line for line in output)


def test_probe_waits_for_focus_within_startup_grace_and_then_runs(catalog: Catalog) -> None:
    clock = SimClock(0.0)
    capture = ScriptedCapture([make_frame(fill=11), make_frame(fill=22)], clock=clock)
    # Terminal owns focus for the first 2 checks, then user switches to game.
    focus = _SequenceFocus([False, False, True, True, True])
    output: list[str] = []
    result = run_probe(
        catalog=catalog,
        profile=catalog.default_profile(),
        capture=capture,
        detector=ScriptedDetector([[]]),
        focus_monitor=focus,
        duration_s=0.05,
        frame_interval_s=0.02,
        startup_grace_s=1.0,
        clock=clock,
        sleep_fn=clock.advance,
        output=output.append,
    )
    assert result.error is None
    assert result.focus_lost is False
    assert result.frames >= 1  # duration is counted only after focus is acquired
    assert any("WAITING FOR FOCUS" in line for line in output)
    assert any("FOCUS ACQUIRED" in line for line in output)
    assert clock() >= 0.2 + 0.05  # 2 grace waits * 0.2s + active duration


def test_probe_focus_grace_expires_when_game_window_never_focused(catalog: Catalog) -> None:
    clock = SimClock(0.0)
    capture = ScriptedCapture([make_frame()], clock=clock)
    output: list[str] = []
    result = run_probe(
        catalog=catalog,
        profile=catalog.default_profile(),
        capture=capture,
        detector=ScriptedDetector([[]]),
        focus_monitor=MutableFocusMonitor(False),
        duration_s=0.05,
        frame_interval_s=0.02,
        startup_grace_s=0.3,
        clock=clock,
        sleep_fn=clock.advance,
        output=output.append,
    )
    assert result.frames == 0
    assert result.focus_lost is True
    assert result.error is None
    assert any("WAITING FOR FOCUS" in line for line in output)
    assert any("FOCUS LOST" in line for line in output)
    assert clock() >= 0.3


def test_probe_validates_arguments_and_profile(catalog: Catalog) -> None:
    capture = ScriptedCapture([make_frame()])
    with pytest.raises(ValueError, match="duration_s"):
        run_probe(catalog=catalog, profile=catalog.default_profile(), capture=capture, detector=ScriptedDetector([[]]), duration_s=0)
    with pytest.raises(ValueError, match="frame_interval_s"):
        run_probe(
            catalog=catalog,
            profile=catalog.default_profile(),
            capture=capture,
            detector=ScriptedDetector([[]]),
            frame_interval_s=0,
        )
