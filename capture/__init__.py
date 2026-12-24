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
    "create_focus_monitor",
    "normalize_region",
]
