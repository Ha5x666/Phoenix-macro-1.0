"""Cross-platform top-level window discovery for Live Vision capture regions.

Windows is implemented with ctypes/User32 (no extra dependency).  macOS uses
optional PyObjC/Quartz when installed.  Other platforms return an empty list
and the GUI falls back to a manually entered screen region.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class WindowInfo:
    title: str
    hwnd: int
    left: int
    top: int
    width: int
    height: int
    owner: str = ""

    @property
    def region(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.width, self.height)

    def display_label(self) -> str:
        owner = f"{self.owner} — " if self.owner and self.owner.casefold() not in self.title.casefold() else ""
        return f"{owner}{self.title} [{self.width}x{self.height} @ {self.left},{self.top}]"

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "hwnd": self.hwnd,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "owner": self.owner,
        }


def _list_windows_win32(min_width: int, min_height: int) -> list[WindowInfo]:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: list[WindowInfo] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            title_buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title_buffer, length + 1)
            title = title_buffer.value.strip()
            if not title:
                return True
            rect = wintypes.RECT()
            origin = wintypes.POINT()
            handle = wintypes.HWND(hwnd)
            if (user32.IsIconic(handle)
                    or not user32.GetClientRect(handle, ctypes.byref(rect))
                    or not user32.ClientToScreen(handle, ctypes.byref(origin))):
                return True
            width = int(rect.right - rect.left)
            height = int(rect.bottom - rect.top)
            if width < min_width or height < min_height:
                return True
            if int(rect.left) <= -10000 or int(rect.top) <= -10000:
                return True  # minimised/hidden windows use large negative coordinates
            found.append(
                WindowInfo(
                    title=title,
                    hwnd=int(hwnd or 0),
                    left=int(origin.x),
                    top=int(origin.y),
                    width=width,
                    height=height,
                )
            )
        except Exception:
            return True
        return True

    try:
        user32.EnumWindows(enum_proc(callback), 0)
    except Exception:
        return []
    return found


def _list_windows_macos(min_width: int, min_height: int) -> list[WindowInfo]:  # pragma: no cover - macOS only
    try:
        import Quartz  # type: ignore
    except Exception:
        return []
    result: list[WindowInfo] = []
    try:
        options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        raw = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
        for item in raw:
            if int(item.get("kCGWindowLayer", 0)) != 0:
                continue
            bounds = item.get("kCGWindowBounds") or {}
            width = int(bounds.get("Width", 0))
            height = int(bounds.get("Height", 0))
            if width < min_width or height < min_height:
                continue
            owner = str(item.get("kCGWindowOwnerName", "") or "")
            title = str(item.get("kCGWindowName", "") or owner)
            if not title:
                continue
            result.append(
                WindowInfo(
                    title=title,
                    hwnd=int(item.get("kCGWindowNumber", 0) or 0),
                    left=int(bounds.get("X", 0)),
                    top=int(bounds.get("Y", 0)),
                    width=width,
                    height=height,
                    owner=owner,
                )
            )
    except Exception:
        return []
    return result


def list_windows(*, min_width: int = 80, min_height: int = 60) -> list[WindowInfo]:
    """Return visible top-level windows; empty list if enumeration is unsupported."""
    if sys.platform == "win32":
        windows = _list_windows_win32(min_width, min_height)
    elif sys.platform == "darwin":
        windows = _list_windows_macos(min_width, min_height)
    else:
        windows = []
    windows.sort(key=lambda info: (info.title.casefold(), info.left, info.top))
    return windows


def format_region(region: tuple[int, int, int, int]) -> str:
    return ",".join(str(int(value)) for value in region)


__all__ = ["WindowInfo", "format_region", "list_windows"]


def current_window(hwnd: int, title: str) -> WindowInfo:
    """Resolve the same visible window again, never another matching title."""
    for info in list_windows(min_width=1, min_height=1):
        if info.hwnd == hwnd and info.title == title:
            return info
    raise RuntimeError(f"Window closed, minimized or renamed: {title} (id={hwnd})")


def foreground_matches(hwnd: int) -> bool:
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes

    foreground = ctypes.windll.user32.GetForegroundWindow
    foreground.restype = wintypes.HWND
    return foreground() == hwnd
