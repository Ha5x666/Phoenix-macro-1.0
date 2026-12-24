from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from capture import (
    AlwaysFocusedMonitor,
    CallableCapture,
    CaptureUnavailableError,
    FocusMonitorError,
    Frame,
    MSSScreenCapture,
    RecordedFramesCapture,
    SequenceFrameCapture,
    WindowsFocusMonitor,
    create_focus_monitor,
    normalize_region,
)
from tests.helpers import SimClock, write_test_image


def test_frame_validates_shape_and_dtype() -> None:
    with pytest.raises(ValueError):
        Frame(np.zeros((10, 10, 3), dtype=np.float32))
    with pytest.raises(ValueError):
        Frame(np.zeros((10, 10), dtype=np.uint8))
    with pytest.raises(TypeError):
        Frame("not an image")  # type: ignore[arg-type]
    frame = Frame(np.zeros((12, 20, 3), dtype=np.uint8), origin=(5, 7))
    assert (frame.width, frame.height, frame.origin_x, frame.origin_y) == (20, 12, 5, 7)


def test_sequence_capture_order_loop_and_exhaustion(clock: SimClock) -> None:
    image_a = np.full((8, 8, 3), 10, dtype=np.uint8)
    image_b = np.full((8, 8, 3), 20, dtype=np.uint8)
    capture = SequenceFrameCapture([image_a, Frame(image_b, origin=(4, 5))], loop=True, clock=clock)
    assert capture.is_available()
    first = capture.grab()
    assert int(first.image.mean()) == 10 and first.timestamp == clock.now
    first.image[:] = 255
    assert int(image_a.mean()) == 10  # source frame was not mutated
    clock.advance(1.0)
    second = capture.grab()
    assert int(second.image.mean()) == 20 and second.origin == (4, 5) and second.timestamp == 1.0
    third = capture.grab()
    assert int(third.image.mean()) == 10  # looped to the first frame

    no_loop = SequenceFrameCapture([image_a], loop=False, clock=clock)
    no_loop.grab()
    with pytest.raises(CaptureUnavailableError, match="exhausted"):
        no_loop.grab()
    no_loop.set_available(False)
    with pytest.raises(CaptureUnavailableError):
        no_loop.grab()
    assert not no_loop.is_available()


def test_sequence_capture_requires_frames() -> None:
    with pytest.raises(ValueError):
        SequenceFrameCapture([])


def test_callable_capture_wraps_provider_errors(clock: SimClock) -> None:
    calls = {"n": 0}

    def provider() -> np.ndarray:
        calls["n"] += 1
        if calls["n"] == 1:
            return np.zeros((4, 4, 3), dtype=np.uint8)
        raise RuntimeError("device lost")

    capture = CallableCapture(provider, clock=clock)
    frame = capture.grab()
    assert frame.source == "sequence" and frame.sequence == 0
    with pytest.raises(CaptureUnavailableError, match="device lost"):
        capture.grab()
    capture.set_available(False)
    with pytest.raises(CaptureUnavailableError):
        capture.grab()


def test_recorded_frames_capture_replay(tmp_path: Path, clock: SimClock) -> None:
    directory = tmp_path / "frames"
    directory.mkdir()
    assert write_test_image(directory / "frame_02.png", np.full((10, 12, 3), 80, dtype=np.uint8))
    assert write_test_image(directory / "frame_01.png", np.full((10, 12, 3), 40, dtype=np.uint8))
    (directory / "notes.txt").write_text("ignored", encoding="utf-8")

    capture = RecordedFramesCapture(directory, loop=True, clock=clock)
    assert capture.is_available()
    first = capture.grab()
    second = capture.grab()
    third = capture.grab()
    assert int(first.image.mean()) == 40 and first.sequence == 0
    assert int(second.image.mean()) == 80 and second.sequence == 1
    assert int(third.image.mean()) == 40 and third.sequence == 0
    assert not list(directory.glob("*.jpg"))

    single = RecordedFramesCapture(directory, loop=False, clock=clock)
    single.grab()
    single.grab()
    with pytest.raises(CaptureUnavailableError, match="exhausted"):
        single.grab()

    empty = RecordedFramesCapture(tmp_path / "missing")
    assert not empty.is_available()
    with pytest.raises(CaptureUnavailableError):
        empty.grab()


def test_recorded_frames_capture_rejects_corrupt_frame(tmp_path: Path) -> None:
    (tmp_path / "broken.png").write_bytes(b"not a png")
    capture = RecordedFramesCapture(tmp_path)
    with pytest.raises(CaptureUnavailableError, match="cannot decode"):
        capture.grab()


def test_normalize_region_accepts_dict_and_sequence() -> None:
    assert normalize_region((1, 2, 30, 40)) == {"left": 1, "top": 2, "width": 30, "height": 40}
    assert normalize_region({"left": 0, "top": 0, "width": 5, "height": 6})["width"] == 5
    assert normalize_region(None) is None
    with pytest.raises(ValueError):
        normalize_region((0, 0, 0, 10))
    with pytest.raises(ValueError):
        normalize_region((1, 2, 3))
    with pytest.raises(ValueError):
        normalize_region({"left": 0})


def test_mss_capture_converts_bgra_to_bgr_without_real_screen() -> None:
    class FakeShot:
        def __init__(self, array: np.ndarray) -> None:
            self._array = array

        def __array__(self, dtype=None):
            return np.asarray(self._array, dtype=dtype)

    class FakeSCT:
        def __init__(self) -> None:
            self.monitors = [
                {"left": 0, "top": 0, "width": 100, "height": 80},
                {"left": 10, "top": 20, "width": 100, "height": 80},
            ]
            self.closed = False

        def grab(self, monitor):
            height, width = monitor["height"], monitor["width"]
            raw = np.zeros((height, width, 4), dtype=np.uint8)
            raw[:, :, 0] = 11  # B
            raw[:, :, 1] = 22  # G
            raw[:, :, 2] = 33  # R
            raw[:, :, 3] = 255
            return FakeShot(raw)

        def close(self) -> None:
            self.closed = True

    capture = MSSScreenCapture(monitor=1)
    fake = FakeSCT()
    capture._sct = fake  # inject the fake backend
    assert capture.is_available()
    frame = capture.grab()
    assert frame.image.shape == (80, 100, 3)
    assert tuple(int(v) for v in frame.image[0, 0]) == (11, 22, 33)
    assert frame.origin == (10, 20) and frame.source == "mss"
    capture.close()
    assert fake.closed

    region_capture = MSSScreenCapture(region=(5, 6, 20, 10))
    region_capture._sct = FakeSCT()
    region_frame = region_capture.grab()
    assert region_frame.image.shape == (10, 20, 3)
    assert region_frame.origin == (5, 6)

    bad_capture = MSSScreenCapture(monitor=99)
    bad_capture._sct = FakeSCT()
    assert not bad_capture.is_available()
    with pytest.raises(CaptureUnavailableError):
        bad_capture.grab()


def test_capture_backend_errors_are_wrapped() -> None:
    class BrokenSCT:
        monitors = [{"left": 0, "top": 0, "width": 10, "height": 10}, {"left": 0, "top": 0, "width": 10, "height": 10}]

        def grab(self, monitor):
            raise RuntimeError("permission denied")

        def close(self):
            pass

    capture = MSSScreenCapture()
    capture._sct = BrokenSCT()
    with pytest.raises(CaptureUnavailableError, match="permission denied"):
        capture.grab()


def test_always_focused_and_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    assert AlwaysFocusedMonitor().has_focus()
    assert isinstance(create_focus_monitor(None), AlwaysFocusedMonitor)
    if sys.platform == "win32":
        assert isinstance(create_focus_monitor("Roblox"), WindowsFocusMonitor)
    monkeypatch.setattr(sys, "platform", "plan9")
    with pytest.raises(FocusMonitorError, match="not implemented"):
        create_focus_monitor("Roblox")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-specific focus monitor")
def test_windows_focus_monitor_checks_foreground_title(monkeypatch: pytest.MonkeyPatch) -> None:
    monitor = WindowsFocusMonitor("Roblox")
    monkeypatch.setattr(WindowsFocusMonitor, "_foreground_title", lambda self: "Roblox Player")
    assert monitor.has_focus()
    monkeypatch.setattr(WindowsFocusMonitor, "_foreground_title", lambda self: "Another Window")
    assert not monitor.has_focus()
    monkeypatch.setattr(WindowsFocusMonitor, "_foreground_title", lambda self: "")
    assert not monitor.has_focus()

    def boom(self):
        raise OSError("api failed")

    monkeypatch.setattr(WindowsFocusMonitor, "_foreground_title", boom)
    assert not monitor.has_focus()
    with pytest.raises(FocusMonitorError):
        WindowsFocusMonitor("")
