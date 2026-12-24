"""Capture-layer exceptions."""

from __future__ import annotations


class CaptureError(RuntimeError):
    """Base error for the capture subsystem."""


class CaptureUnavailableError(CaptureError):
    """No frame can be captured (window closed, permissions, empty replay...)."""


class WaitingForWindow(CaptureError):
    """The selected window is present but not in the foreground."""


class FocusMonitorError(CaptureError):
    """The platform focus monitor cannot be initialised."""
