"""Rolling computer-vision performance metrics (capture FPS, processing FPS, ms)."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping


@dataclass(frozen=True)
class VisionMetricsSnapshot:
    frames: int = 0
    capture_fps: float = 0.0
    process_fps: float = 0.0
    process_ms: float = 0.0
    resolution: tuple[int, int] | None = None
    template_count: int = 0
    threshold: float = 0.0
    detected_count: int = 0
    missed_frames: int = 0
    p95_ms: float = 0.0
    full_scan_ms: float = 0.0
    tracking_ms: float = 0.0
    roi_used: bool = False
    class_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "frames": int(self.frames),
            "capture_fps": round(float(self.capture_fps), 2),
            "process_fps": round(float(self.process_fps), 2),
            "process_ms": round(float(self.process_ms), 2),
            "resolution": list(self.resolution) if self.resolution is not None else None,
            "template_count": int(self.template_count),
            "threshold": round(float(self.threshold), 4),
            "detected_count": int(self.detected_count),
            "missed_frames": int(self.missed_frames),
            "p95_ms": round(float(self.p95_ms), 2),
            "full_scan_ms": round(float(self.full_scan_ms), 2),
            "tracking_ms": round(float(self.tracking_ms), 2),
            "roi_used": bool(self.roi_used),
            "class_counts": dict(sorted(self.class_counts.items())),
        }


class VisionMetricsTracker:
    """Thread-safe rolling metrics for one capture/vision pipeline.

    ``capture_fps`` is the measured capture cycle rate over the rolling time
    window (including the configured frame interval), while ``process_fps``
    is the throughput of the OpenCV stage itself (``1 / mean processing s``).
    ``missed_frames`` counts iterations that overran the configured interval.
    """

    def __init__(
        self,
        *,
        threshold: float = 0.90,
        template_count: int = 0,
        clock: Callable[[], float] = time.monotonic,
        window: int = 60,
    ) -> None:
        if window <= 0:
            raise ValueError("window must be positive")
        self.clock = clock
        self.window = int(window)
        self._lock = threading.RLock()
        self._threshold = float(threshold)
        self._template_count = int(template_count)
        self._timestamps: deque[float] = deque(maxlen=self.window)
        self._process_ms: deque[float] = deque(maxlen=self.window)
        self._last_now: float | None = None
        self._frames = 0
        self._missed = 0
        self._last: VisionMetricsSnapshot | None = None
        self._last_full_scan_ms = 0.0
        self._last_tracking_ms = 0.0
        self._last_roi_used = False
        self._class_counts: Counter[str] = Counter()

    def configure(self, *, threshold: float | None = None, template_count: int | None = None) -> None:
        with self._lock:
            if threshold is not None:
                self._threshold = float(threshold)
            if template_count is not None:
                self._template_count = int(template_count)
            if self._last is not None:
                self._last = replace(
                    self._last,
                    threshold=self._threshold,
                    template_count=self._template_count,
                )

    def reset(self) -> None:
        with self._lock:
            self._timestamps.clear()
            self._process_ms.clear()
            self._last_now = None
            self._frames = 0
            self._missed = 0
            self._last = None
            self._last_full_scan_ms = 0.0
            self._last_tracking_ms = 0.0
            self._last_roi_used = False
            self._class_counts.clear()

    def record(
        self,
        *,
        capture_s: float = 0.0,
        process_s: float = 0.0,
        resolution: tuple[int, int] | None = None,
        detected_count: int = 0,
        now: float | None = None,
        interval_s: float | None = None,
        full_scan_ms: float | None = None,
        tracking_ms: float | None = None,
        roi_used: bool = False,
        class_counts: Mapping[str, int] | None = None,
    ) -> VisionMetricsSnapshot:
        capture_s = max(0.0, float(capture_s))
        process_s = max(0.0, float(process_s))
        with self._lock:
            current = float(self.clock() if now is None else now)
            if self._last_now is not None and interval_s is not None and interval_s > 0:
                elapsed = current - self._last_now
                if elapsed > float(interval_s) + 1e-9:
                    self._missed += max(0, int(elapsed / float(interval_s) + 1e-9) - 1)
            self._last_now = current
            self._frames += 1
            self._timestamps.append(current)
            self._process_ms.append(process_s * 1000.0)
            if full_scan_ms is not None:
                self._last_full_scan_ms = float(full_scan_ms)
            if tracking_ms is not None:
                self._last_tracking_ms = float(tracking_ms)
            self._last_roi_used = bool(roi_used)
            if class_counts is not None:
                self._class_counts = Counter({str(k): int(v) for k, v in class_counts.items()})
            timestamps = list(self._timestamps)
            if len(timestamps) >= 2:
                span = timestamps[-1] - timestamps[0]
                capture_fps = (len(timestamps) - 1) / span if span > 1e-9 else 0.0
            else:
                cycle = (float(interval_s) if interval_s else 0.0) + capture_s + process_s
                capture_fps = 1.0 / cycle if cycle > 1e-9 else 0.0
            mean_process_s = (sum(self._process_ms) / len(self._process_ms)) / 1000.0
            process_fps = 1.0 / mean_process_s if mean_process_s > 1e-9 else capture_fps
            ordered = sorted(self._process_ms)
            p95_index = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
            p95_ms = ordered[p95_index] if ordered else 0.0
            snapshot = VisionMetricsSnapshot(
                frames=self._frames,
                capture_fps=capture_fps,
                process_fps=process_fps,
                process_ms=sum(self._process_ms) / len(self._process_ms),
                resolution=(int(resolution[0]), int(resolution[1])) if resolution is not None else None,
                template_count=self._template_count,
                threshold=self._threshold,
                detected_count=int(detected_count),
                missed_frames=self._missed,
                p95_ms=p95_ms,
                full_scan_ms=self._last_full_scan_ms,
                tracking_ms=self._last_tracking_ms,
                roi_used=self._last_roi_used,
                class_counts=dict(sorted(self._class_counts.items())),
            )
            self._last = snapshot
            return snapshot

    def snapshot(self) -> VisionMetricsSnapshot:
        with self._lock:
            if self._last is None:
                return VisionMetricsSnapshot(
                    template_count=self._template_count,
                    threshold=self._threshold,
                )
            return self._last


__all__ = ["VisionMetricsSnapshot", "VisionMetricsTracker"]
