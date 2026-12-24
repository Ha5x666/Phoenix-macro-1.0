"""Preview coordinate mapping (aspect-fit letterboxing) and clickable preview."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QPixmap, QResizeEvent
from PySide6.QtWidgets import QLabel


@dataclass(frozen=True)
class FitRect:
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height


def fit_rect(content_width: float, content_height: float, widget_width: float, widget_height: float) -> FitRect:
    """Return the aspect-ratio-preserving rect of content inside a widget."""
    if content_width <= 0 or content_height <= 0 or widget_width <= 0 or widget_height <= 0:
        return FitRect(0.0, 0.0, 0.0, 0.0)
    scale = min(float(widget_width) / float(content_width), float(widget_height) / float(content_height))
    width = float(content_width) * scale
    height = float(content_height) * scale
    x = (float(widget_width) - width) / 2.0
    y = (float(widget_height) - height) / 2.0
    return FitRect(x, y, width, height)


def widget_to_frame(
    x: float,
    y: float,
    fit: FitRect,
    frame_width: int,
    frame_height: int,
) -> tuple[float, float] | None:
    """Map a point inside the preview widget to frame pixels (None outside image)."""
    if fit.width <= 0 or fit.height <= 0:
        return None
    if not (fit.x <= x <= fit.right and fit.y <= y <= fit.bottom):
        return None
    fx = (float(x) - fit.x) / fit.width * float(frame_width)
    fy = (float(y) - fit.y) / fit.height * float(frame_height)
    return (
        min(max(0.0, fx), float(frame_width)),
        min(max(0.0, fy), float(frame_height)),
    )


def frame_rect_to_widget(
    bbox: tuple[int, int, int, int] | tuple[float, float, float, float],
    fit: FitRect,
    frame_width: int,
    frame_height: int,
) -> FitRect:
    """Map a frame-pixel bbox to widget coordinates (accounts for letterbox offsets)."""
    if fit.width <= 0 or fit.height <= 0 or frame_width <= 0 or frame_height <= 0:
        return FitRect(0.0, 0.0, 0.0, 0.0)
    x, y, w, h = (float(value) for value in bbox)
    sx = fit.width / float(frame_width)
    sy = fit.height / float(frame_height)
    return FitRect(fit.x + x * sx, fit.y + y * sy, w * sx, h * sy)


class PreviewLabel(QLabel):
    """Clickable preview label with frame coordinates and optional region drag."""

    frameClicked = Signal(float, float)
    regionSelected = Signal(int, int, int, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self._frame_size: tuple[int, int] = (0, 0)
        self._drag_start: QPoint | None = None
        self._drag_current: QPoint | None = None
        self.region_select_enabled = False

    def set_frame_size(self, width: int, height: int) -> None:
        if width > 0 and height > 0:
            self._frame_size = (int(width), int(height))

    def current_fit_rect(self) -> FitRect:
        pixmap = self.pixmap()
        widget_w = max(1, self.width())
        widget_h = max(1, self.height())
        if pixmap is not None and not pixmap.isNull():
            return fit_rect(pixmap.width(), pixmap.height(), widget_w, widget_h)
        if self._frame_size[0] > 0 and self._frame_size[1] > 0:
            return fit_rect(self._frame_size[0], self._frame_size[1], widget_w, widget_h)
        return FitRect(0.0, 0.0, 0.0, 0.0)

    def widget_to_frame_point(self, x: float, y: float) -> tuple[float, float] | None:
        if self._frame_size[0] <= 0 or self._frame_size[1] <= 0:
            return None
        return widget_to_frame(x, y, self.current_fit_rect(), *self._frame_size)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self.region_select_enabled:
                self._drag_start = QPoint(int(pos.x()), int(pos.y()))
                self._drag_current = self._drag_start
            mapped = self.widget_to_frame_point(pos.x(), pos.y())
            if mapped is not None:
                self.frameClicked.emit(mapped[0], mapped[1])
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_start is not None:
            pos = event.position()
            self._drag_current = QPoint(int(pos.x()), int(pos.y()))
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start is not None:
            start = self._drag_start
            end = QPoint(int(event.position().x()), int(event.position().y()))
            self._drag_start = None
            self._drag_current = None
            self.region_select_enabled = False
            self.update()
            p1 = self.widget_to_frame_point(start.x(), start.y())
            p2 = self.widget_to_frame_point(end.x(), end.y())
            if p1 is not None and p2 is not None and self._frame_size[0] > 0:
                x0, x1 = sorted((p1[0], p2[0]))
                y0, y1 = sorted((p1[1], p2[1]))
                if x1 - x0 >= 3 and y1 - y0 >= 3:
                    self.regionSelected.emit(
                        int(round(x0)),
                        int(round(y0)),
                        int(round(x1 - x0)),
                        int(round(y1 - y0)),
                    )
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        super().paintEvent(event)
        if self._drag_start is not None and self._drag_current is not None:
            from PySide6.QtGui import QColor, QPainter, QPen

            painter = QPainter(self)
            painter.setPen(QPen(QColor(255, 255, 255), 2, Qt.PenStyle.DashLine))
            rect = QRect(self._drag_start, self._drag_current).normalized()
            painter.drawRect(rect)
            painter.end()


__all__ = [
    "FitRect",
    "PreviewLabel",
    "fit_rect",
    "frame_rect_to_widget",
    "widget_to_frame",
]
