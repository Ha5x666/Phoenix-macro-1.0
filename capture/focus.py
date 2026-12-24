"""Focus monitoring for the target game window.

Focus monitoring is deliberately read-only and platform specific.  It never
sends input.  If support for a platform is missing, creation raises
:class:`FocusMonitorError` instead of silently pretending the window is
focused.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Protocol, runtime_checkable

from .errors import FocusMonitorError


@runtime_checkable
class FocusMonitor(Protocol):
    def has_focus(self) -> bool: ...

    def describe(self) -> str: ...


class AlwaysFocusedMonitor:
    """For recorded-frame replay and deterministic tests only."""

    def has_focus(self) -> bool:
        return True

    def describe(self) -> str:
        return "assumed-focused (offline mode)"


class WindowsFocusMonitor:
    """Win32 foreground-window title check (ctypes, no extra dependency)."""

    def __init__(self, window_title_substring: str) -> None:
        if not window_title_substring:
            raise FocusMonitorError("window_title_substring must not be empty")
        if sys.platform != "win32":  # pragma: no cover - platform guard
            raise FocusMonitorError("WindowsFocusMonitor is only available on Windows")
        self.window_title_substring = window_title_substring

    def _foreground_title(self) -> str:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value

    def has_focus(self) -> bool:
        try:
            title = self._foreground_title()
        except Exception:
            return False
        return self.window_title_substring.casefold() in title.casefold()

    def describe(self) -> str:
        return f"Windows foreground title contains '{self.window_title_substring}'"


class MacOSFocusMonitor:
    """macOS frontmost-application check through PyObjC (Cocoa)."""

    def __init__(self, window_title_substring: str) -> None:
        if not window_title_substring:
            raise FocusMonitorError("window_title_substring must not be empty")
        if sys.platform != "darwin":  # pragma: no cover - platform guard
            raise FocusMonitorError("MacOSFocusMonitor is only available on macOS")
        try:  # pragma: no cover - requires macOS + pyobjc
            from AppKit import NSWorkspace  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise FocusMonitorError(
                "macOS focus monitoring needs PyObjC: pip install pyobjc-framework-Cocoa "
                "and Screen Recording + Accessibility permissions"
            ) from exc
        self._workspace = NSWorkspace.sharedWorkspace()  # pragma: no cover
        self.window_title_substring = window_title_substring

    def has_focus(self) -> bool:  # pragma: no cover - requires macOS
        try:
            app = self._workspace.frontmostApplication()
            name = str(app.localizedName() or "")
            bundle = str(app.bundleIdentifier() or "")
            return (
                self.window_title_substring.casefold() in name.casefold()
                or self.window_title_substring.casefold() in bundle.casefold()
            )
        except Exception:
            return False

    def describe(self) -> str:
        return f"macOS frontmost app contains '{self.window_title_substring}'"


class LinuxFocusMonitor:
    """Experimental X11 focus check using ``xdotool`` when installed.

    Wayland sessions commonly deny global active-window queries, so failure
    returns ``False`` and the engine stops safely.
    """

    def __init__(self, window_title_substring: str) -> None:
        if not window_title_substring:
            raise FocusMonitorError("window_title_substring must not be empty")
        self.window_title_substring = window_title_substring

    def has_focus(self) -> bool:  # pragma: no cover - requires X11 + xdotool
        try:
            result = subprocess.run(
                ["xdotool", "getactivewindow", "getwindowname"],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
        except Exception:
            return False
        if result.returncode != 0:
            return False
        return self.window_title_substring.casefold() in result.stdout.casefold()

    def describe(self) -> str:
        return f"Linux (xdotool, experimental) active window contains '{self.window_title_substring}'"


def create_focus_monitor(window_title_substring: str | None) -> FocusMonitor:
    """Create a platform-appropriate monitor; ``None`` means offline replay."""
    if not window_title_substring:
        return AlwaysFocusedMonitor()
    if sys.platform == "win32":
        return WindowsFocusMonitor(window_title_substring)
    if sys.platform == "darwin":
        return MacOSFocusMonitor(window_title_substring)
    if sys.platform.startswith("linux"):
        return LinuxFocusMonitor(window_title_substring)
    raise FocusMonitorError(f"focus monitoring is not implemented for platform '{sys.platform}'")


__all__ = [
    "AlwaysFocusedMonitor",
    "FocusMonitor",
    "LinuxFocusMonitor",
    "MacOSFocusMonitor",
    "WindowsFocusMonitor",
    "create_focus_monitor",
]
