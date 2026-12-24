import numpy as np
import pytest

from capture import MSSScreenCapture, CaptureUnavailableError, WindowInfo, windows
from capture.errors import WaitingForWindow
from engine.simulation import SyntheticWorld


class Screen:
    def __init__(self):
        self.regions = []

    def grab(self, region):
        self.regions.append(region)
        return np.full((region["height"], region["width"], 4), 71, np.uint8)


@pytest.fixture
def bound(monkeypatch):
    target = WindowInfo("Roblox", 42, -1440, 60, 800, 600)
    visible = [target]
    monkeypatch.setattr(windows, "list_windows", lambda **kw: visible)
    monkeypatch.setattr(windows, "foreground_matches", lambda hwnd: hwnd == 42)
    capture = MSSScreenCapture(window=target)
    capture._sct = Screen()
    return capture, visible


def test_window_follows_client_rect_across_monitors(bound):
    capture, visible = bound
    a = capture.grab()
    assert a.origin == (-1440, 60) and a.source == "mss"
    assert a.metadata["hwnd"] == 42 and a.metadata["window"] == "Roblox"
    assert a.metadata["captured_at"] > 0
    visible[0] = WindowInfo("Roblox", 42, 110, 30, 960, 540)
    b = capture.grab()
    assert (b.origin, b.width, b.height) == ((110, 30), 960, 540)
    assert np.all(b.image == 71)


@pytest.mark.parametrize("other", [[], [WindowInfo("Roblox", 99, 0, 0, 800, 600)]])
def test_closed_window_never_falls_back_to_monitor_or_same_title(bound, other):
    capture, visible = bound
    visible[:] = other
    with pytest.raises(CaptureUnavailableError, match="Roblox"):
        capture.grab()
    assert not capture._sct.regions


def test_background_window_not_sampled(bound, monkeypatch):
    capture, _ = bound
    monkeypatch.setattr(windows, "foreground_matches", lambda hwnd: False)
    with pytest.raises(WaitingForWindow):
        capture.grab()
    assert capture.waiting_for_focus and not capture._sct.regions


def test_score_scene_is_explicitly_synthetic(catalog):
    frame = SyntheticWorld(catalog).frame()
    assert (frame.source, frame.width, frame.height) == ("simulation", 640, 360)
    assert "hwnd" not in frame.metadata


def test_focus_loss_during_grab_discards_image(bound, monkeypatch):
    capture, _ = bound
    focused = iter([True, False])
    monkeypatch.setattr(windows, "foreground_matches", lambda hwnd: next(focused))
    with pytest.raises(WaitingForWindow):
        capture.grab()
    assert capture.waiting_for_focus


def test_window_resize_during_grab_discards_image(bound, monkeypatch):
    capture, visible = bound
    grab = capture._sct.grab

    def resize(region):
        visible[0] = WindowInfo("Roblox", 42, -1440, 60, 900, 600)
        return grab(region)

    monkeypatch.setattr(capture._sct, "grab", resize)
    with pytest.raises(CaptureUnavailableError, match="moved"):
        capture.grab()


def test_capture_failure_reports_specific_backend_detail():
    from i18n import Translator

    message = Translator("ru_RU").live_error_text("capture_unavailable", "MSS: permission denied")
    assert "MSS: permission denied" in message
