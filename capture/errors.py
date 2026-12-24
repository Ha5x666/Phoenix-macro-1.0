"""Capture-layer exceptions."""

from __future__ import annotations


class CaptureError(RuntimeError):
    """Base error for the capture subsystem."""


class CaptureUnavailableError(CaptureError):
    """No frame can be captured (window closed, permissions, empty replay...)."""


class FocusMonitorError(CaptureError):
    """The platform focus monitor cannot be initialised."""
