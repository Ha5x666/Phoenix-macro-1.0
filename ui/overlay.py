"""Transparent click-through overlay window with screen/DPI coordinate mapping.

Windows placement uses physical client coordinates. The window stays hidden
until the OS confirms capture exclusion. Other platforms use the Qt preview.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

WDA_EXCLUDEFROMCAPTURE = 0x00000011
_STATUS_COLORS = {
    "confirmed": QColor(0, 220, 0),
    "candidate": QColor(220, 200, 0),
    "ambiguous": QColor(255, 140, 0),
    "lost": QColor(150, 150, 150),
    "unknown": QColor(170, 170, 170),
}


@dataclass(frozen=True)
class OverlayItem:
    bbox: tuple[float, float, float, float]  # frame-local pixels
    label: str
    confidence: float
    track_id: int | None = None
    status: str = "candidate"


@dataclass(frozen=True)
class OverlayGeometry:
    x: int
    y: int
    width: int
    height: int


def overlay_window_geometry(frame_origin: tuple[int, int], frame_size: tuple[int, int], dpr: float = 1.0) -> OverlayGeometry:
    """Map captured frame physical pixels to Qt logical window geometry."""
    if dpr <= 0:
        raise ValueError("dpr must be positive")
    ox, oy = frame_origin
    width, height = frame_size
    if width <= 0 or height <= 0:
        raise ValueError("frame size must be positive")
    x = int(round(float(ox) / dpr))
    y = int(round(float(oy) / dpr))
    w = max(1, int(round(float(width) / dpr)))
    h = max(1, int(round(float(height) / dpr)))
    return OverlayGeometry(x, y, w, h)


def frame_rect_to_overlay(
    bbox: Sequence[float],
    frame_origin: tuple[int, int] = (0, 0),
    dpr: float = 1.0,
) -> tuple[float, float, float, float]:
    """Map frame-local physical bbox to overlay-window local logical coords."""
    if dpr <= 0:
        raise ValueError("dpr must be positive")
    x, y, w, h = (float(value) for value in bbox)
    ox, oy = frame_origin
    return (
        (float(ox) + x - float(ox)) / dpr,
        (float(oy) + y - float(oy)) / dpr,
        w / dpr,
        h / dpr,
    )


def overlay_support() -> dict[str, Any]:
    if sys.platform == "win32" and sys.getwindowsversion().build >= 19041:
        return {"platform": "win32", "supported": True, "capture_exclusion": "WDA_EXCLUDEFROMCAPTURE"}
    return {"platform": sys.platform, "supported": False, "capture_exclusion": "none"}


class OverlayWindow(QWidget):
    """Frameless transparent, mouse/keyboard-transparent overlay."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.items: list[OverlayItem] = []
        self.frame_origin: tuple[int, int] = (0, 0)
        self.frame_size: tuple[int, int] = (0, 0)
        self.dpr: float = 1.0
        self._capture_excluded = False
        self._target_hwnd: int | None = None
        self._last_foreground_title: str | None = None
        self._focus_monitor: Any = None
        self._target_window_valid: Callable[[], bool] | None = None
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(100)
        self.refresh_timer.timeout.connect(self.refresh_visibility)
        self.support = overlay_support()

    @property
    def capture_excluded(self) -> bool:
        return self._capture_excluded

    def set_items(self, items: Sequence[OverlayItem]) -> None:
        self.items = list(items)
        self.update()

    def set_geometry_from_frame(
        self,
        frame_origin: tuple[int, int],
        frame_size: tuple[int, int],
        dpr: float = 1.0,
    ) -> None:
        self.frame_origin = (int(frame_origin[0]), int(frame_origin[1]))
        self.frame_size = (int(frame_size[0]), int(frame_size[1]))
        self.dpr = float(dpr) if dpr > 0 else 1.0
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            # Physical virtual-desktop coordinates, including negative monitor origins.
            handle = wintypes.HWND(int(self.winId()))
            user = ctypes.windll.user32
            if not user.SetWindowPos(handle, wintypes.HWND(-1), *self.frame_origin,
                                     *self.frame_size, 0x0010):  # SWP_NOACTIVATE
                raise ctypes.WinError()
            rect = wintypes.RECT()
            if not user.GetWindowRect(handle, ctypes.byref(rect)):
                raise ctypes.WinError()
            if (rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top) != (*self.frame_origin, *self.frame_size):
                raise RuntimeError("SetWindowPos: DPI / geometry mismatch")
            self.dpr = self.devicePixelRatioF()
            return
        geom = overlay_window_geometry(self.frame_origin, self.frame_size, self.dpr)
        self.setGeometry(geom.x, geom.y, geom.width, geom.height)

    def set_target(
        self,
        *,
        focus_monitor: Any = None,
        window_valid: Callable[[], bool] | None = None,
        hwnd: int | None = None,
    ) -> None:
        self._focus_monitor = focus_monitor
        self._target_window_valid = window_valid
        self._target_hwnd = hwnd

    def show_overlay(self) -> bool:
        if not self.support["supported"]:
            return False
        import ctypes
        from ctypes import wintypes

        user = ctypes.windll.user32
        handle = wintypes.HWND(int(self.winId()))
        affinity = wintypes.DWORD()
        self._capture_excluded = False
        if not user.SetWindowDisplayAffinity(handle, WDA_EXCLUDEFROMCAPTURE):
            raise RuntimeError(f"SetWindowDisplayAffinity: {ctypes.WinError()}")
        if not user.GetWindowDisplayAffinity(handle, ctypes.byref(affinity)):
            raise ctypes.WinError()
        if affinity.value != WDA_EXCLUDEFROMCAPTURE:
            return False
        self._capture_excluded = True
        self.show()
        self.set_geometry_from_frame(self.frame_origin, self.frame_size)
        self.refresh_timer.start()
        self.refresh_visibility()
        return self.isVisible()

    def refresh_visibility(self) -> None:
        try:
            if self._target_window_valid and not self._target_window_valid():
                self.hide_overlay()
        except Exception:
            self.hide_overlay()

    def hide_overlay(self) -> None:
        self.refresh_timer.stop()
        self.hide()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.refresh_timer.stop()
        super().closeEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = QFont("Segoe UI", 9)
        font.setBold(True)
        painter.setFont(font)
        for item in self.items:
            x, y, w, h = frame_rect_to_overlay(item.bbox, self.frame_origin, self.dpr)
            color = _STATUS_COLORS.get(item.status, _STATUS_COLORS["candidate"])
            painter.setPen(QPen(color, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(int(x), int(y), max(1, int(w)), max(1, int(h)))
            pct = int(round(max(0.0, min(1.0, item.confidence)) * 100.0))
            track = f" #{item.track_id}" if item.track_id is not None else ""
            text = f"{item.label} {pct}%{track} [{item.status}]"
            metrics = painter.fontMetrics()
            tw = metrics.horizontalAdvance(text) + 8
            th = metrics.height() + 4
            tx = max(0, min(self.width() - tw - 1, int(x)))
            ty = int(y) - th
            if ty < 0:
                ty = min(self.height() - th - 1, int(y + h))
            ty = max(0, ty)
            painter.fillRect(QRect(tx, ty, tw, th), QColor(0, 0, 0, 190))
            painter.setPen(color)
            painter.drawText(tx + 4, ty + metrics.ascent() + 2, text)
        painter.end()


__all__ = [
    "OverlayGeometry",
    "OverlayItem",
    "OverlayWindow",
    "frame_rect_to_overlay",
    "overlay_support",
    "overlay_window_geometry",
]
