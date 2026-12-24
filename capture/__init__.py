"""Capture package: frames, capture sources and focus monitoring."""

from .errors import CaptureError, CaptureUnavailableError, FocusMonitorError
from .focus import (
    AlwaysFocusedMonitor,
    FocusMonitor,
    LinuxFocusMonitor,
    MacOSFocusMonitor,
    WindowsFocusMonitor,
    create_focus_monitor,
)
from .models import Frame
from .sources import (
    CallableCapture,
    CaptureSource,
    MSSScreenCapture,
    RecordedFramesCapture,
    SequenceFrameCapture,
    normalize_region,
)
from .windows import WindowInfo, format_region, list_windows

__all__ = [
    "AlwaysFocusedMonitor",
    "CallableCapture",
    "CaptureError",
    "CaptureSource",
    "CaptureUnavailableError",
    "FocusMonitor",
    "FocusMonitorError",
    "Frame",
    "LinuxFocusMonitor",
    "MSSScreenCapture",
    "MacOSFocusMonitor",
    "RecordedFramesCapture",
    "SequenceFrameCapture",
    "WindowsFocusMonitor",
    "WindowInfo",
    "create_focus_monitor",
    "format_region",
    "list_windows",
    "normalize_region",
]
