"""Transparent click-through overlay window with screen/DPI coordinate mapping.

The overlay is a normal top-level Qt window (no injection/modification of the
game).  On Windows it attempts ``SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)``
so the overlay itself is not captured into the analysed frame; if that is not
supported the overlay refuses to show and the built-in annotated preview remains
the guaranteed fallback.  On macOS the same Qt widget architecture is kept;
input transparency / capture exclusion capabilities differ by OS and are
reported by :func:`overlay_support`.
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
    if sys.platform == "win32":
        return {"platform": "win32", "supported": True, "capture_exclusion": "WDA_EXCLUDEFROMCAPTURE"}
    if sys.platform == "darwin":
        return {"platform": "darwin", "supported": True, "capture_exclusion": "qt-architecture-only"}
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

    def _try_exclude_from_capture(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            import ctypes

            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            result = user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            return bool(result)
        except Exception:
            return False

    def show_overlay(self) -> bool:
        if not self.support.get("supported", False):
            return False
        self.show()
        if sys.platform == "win32":
            self._capture_excluded = self._try_exclude_from_capture()
            if not self._capture_excluded:
                # Guarantee the overlay cannot contaminate analysed frames.
                self.hide()
                return False
        else:
            self._capture_excluded = False
        self.refresh_timer.start()
        return True

    def refresh_visibility(self) -> None:
        if not self.isVisible():
            return
        if self._target_window_valid is not None:
            try:
                if not self._target_window_valid():
                    self.hide()
                    return
            except Exception:
                self.hide()
                return
        if self._focus_monitor is not None:
            try:
                focused = bool(self._focus_monitor.has_focus())
            except Exception:
                focused = False
            if not focused:
                self.hide()
                return
        if not self.isVisible():
            self.show()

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
