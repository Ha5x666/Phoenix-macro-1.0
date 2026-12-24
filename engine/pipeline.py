"""Decoupled capture / vision pipeline that always sees the latest frame.

Capture and OpenCV recognition run in separate worker threads.  A single
"latest frame" slot is overwritten when capture is faster than recognition, so
stale frames never accumulate in a queue.  Callers read the latest completed
snapshot without blocking; this is the building block for responsive real mode
and Live Vision.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from capture.errors import WaitingForWindow
from capture.models import Frame
from capture.sources import CaptureSource
from vision.metrics import VisionMetricsSnapshot, VisionMetricsTracker
from vision.models import Observation


@dataclass(frozen=True)
class PipelineSnapshot:
    frame: Frame | None
    observations: tuple[Observation, ...] = ()
    frame_index: int = 0
    captured_at: float = 0.0
    processed_at: float = 0.0
    capture_ms: float = 0.0
    process_ms: float = 0.0
    captured_frames: int = 0
    processed_frames: int = 0
    skipped_frames: int = 0
    missed_frames: int = 0
    error_code: str | None = None
    error: str | None = None
    metrics: VisionMetricsSnapshot | None = None


class LatestFramePipeline:
    """Two independent worker loops: capture producer + latest-frame consumer."""

    def __init__(
        self,
        capture: CaptureSource,
        detector: Any,
        *,
        clock: Callable[[], float] = time.monotonic,
        perf_clock: Callable[[], float] = time.perf_counter,
        capture_interval_s: float = 0.0,
        threshold: float = 0.90,
        template_count: int = 0,
        on_snapshot: Callable[[PipelineSnapshot], None] | None = None,
        on_error: Callable[[str, str], None] | None = None,
        stop_on_capture_error: bool = False,
    ) -> None:
        if capture_interval_s < 0:
            raise ValueError("capture_interval_s must not be negative")
        self.capture = capture
        self.detector = detector
        self.clock = clock
        self._perf_clock = perf_clock
        self.capture_interval_s = float(capture_interval_s)
        self.on_snapshot = on_snapshot
        self.on_error = on_error
        self.stop_on_capture_error = bool(stop_on_capture_error)
        self.metrics = VisionMetricsTracker(
            threshold=threshold,
            template_count=template_count,
            clock=clock,
        )
        self._lock = threading.RLock()
        self._pending: tuple[Frame, float, float] | None = None
        self._latest: PipelineSnapshot | None = None
        self._frame_event = threading.Event()
        self._stop_event = threading.Event()
        self._capture_thread: threading.Thread | None = None
        self._vision_thread: threading.Thread | None = None
        self._capture_index = 0
        self._processed_index = 0
        self._skipped = 0
        self._last_error: tuple[str, str] | None = None

    # ------------------------------------------------------------------ properties
    @property
    def is_running(self) -> bool:
        capture_thread = self._capture_thread
        vision_thread = self._vision_thread
        return bool(
            (capture_thread is not None and capture_thread.is_alive())
            or (vision_thread is not None and vision_thread.is_alive())
        )

    @property
    def skipped_frames(self) -> int:
        with self._lock:
            return self._skipped

    @property
    def latest_error(self) -> tuple[str, str] | None:
        with self._lock:
            return self._last_error

    def latest(self) -> PipelineSnapshot | None:
        with self._lock:
            return self._latest

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        with self._lock:
            if self.is_running:
                return
            self._stop_event.clear()
            self._frame_event.clear()
            self._capture_thread = threading.Thread(
                target=self._capture_loop,
                name="phoenix-capture-loop",
                daemon=True,
            )
            self._vision_thread = threading.Thread(
                target=self._vision_loop,
                name="phoenix-vision-loop",
                daemon=True,
            )
            self._capture_thread.start()
            self._vision_thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        self._frame_event.set()
        current = threading.current_thread()
        for thread in (self._capture_thread, self._vision_thread):
            if thread is not None and thread.is_alive() and thread is not current:
                thread.join(timeout=timeout)
        self._capture_thread = None
        self._vision_thread = None

    # ------------------------------------------------------------------ workers
    def _report_error(self, code: str, detail: str) -> None:
        with self._lock:
            self._last_error = (code, detail)
            snapshot = PipelineSnapshot(
                frame=None,
                frame_index=self._processed_index,
                error_code=code,
                error=detail,
                metrics=self.metrics.snapshot(),
            )
            self._latest = snapshot
        if self.on_error is not None:
            try:
                self.on_error(code, detail)
            except Exception:
                pass
        if self.on_snapshot is not None:
            try:
                self.on_snapshot(snapshot)
            except Exception:
                pass

    def _capture_loop(self) -> None:
        while not self._stop_event.is_set():
            started_perf = self._perf_clock()
            captured_at = float(self.clock())
            try:
                if not self.capture.is_available():
                    self._report_error("capture_unavailable", getattr(self.capture, "last_error", "") or "capture source is unavailable")
                    if self.stop_on_capture_error:
                        break
                    self._stop_event.wait(0.2)
                    continue
                frame = self.capture.grab()
                if not isinstance(frame, Frame):
                    raise RuntimeError("capture returned an invalid frame")
            except WaitingForWindow:
                self._stop_event.wait(0.1)
                continue
            except Exception as exc:
                code = "capture_unavailable" if "unavailable" in str(exc).lower() else "capture_error"
                self._report_error(code, str(exc))
                if self.stop_on_capture_error:
                    break
                self._stop_event.wait(0.2)
                continue
            capture_ms = max(0.0, (self._perf_clock() - started_perf) * 1000.0)
            frame.timestamp = captured_at
            with self._lock:
                self._capture_index += 1
                if self._pending is not None:
                    # Previous pending frame was never processed: overwrite it.
                    self._skipped += 1
                self._pending = (frame, captured_at, capture_ms)
            self._frame_event.set()
            if self.capture_interval_s > 0:
                self._stop_event.wait(self.capture_interval_s)

    def _vision_loop(self) -> None:
        while not self._stop_event.is_set():
            self._frame_event.wait(timeout=0.05)
            self._frame_event.clear()
            if self._stop_event.is_set():
                break
            with self._lock:
                pending = self._pending
                self._pending = None
            if pending is None:
                continue
            frame, captured_at, capture_ms = pending
            started_perf = self._perf_clock()
            try:
                observations = list(self.detector.detect(frame))
                for item in observations:
                    if not isinstance(item, Observation):
                        raise RuntimeError("detector returned an invalid observation")
                observations.sort(key=lambda obs: (-obs.confidence, obs.token_type, obs.bbox))
            except Exception as exc:
                self._report_error("vision_error", f"detector failed: {exc}")
                continue
            process_ms = max(0.0, (self._perf_clock() - started_perf) * 1000.0)
            processed_at = float(self.clock())
            with self._lock:
                self._processed_index += 1
                frame_index = self._processed_index
                skipped = self._skipped
            from collections import Counter

            detector_roi = tuple(getattr(self.detector, "roi", (0.0, 0.0, 1.0, 1.0)))
            metrics = self.metrics.record(
                capture_s=capture_ms / 1000.0,
                process_s=process_ms / 1000.0,
                resolution=(frame.width, frame.height),
                detected_count=len(observations),
                now=processed_at,
                interval_s=self.capture_interval_s if self.capture_interval_s > 0 else None,
                full_scan_ms=float(getattr(self.detector, "last_full_scan_ms", 0.0) or 0.0),
                tracking_ms=float(getattr(self.detector, "last_tracking_ms", 0.0) or 0.0),
                roi_used=detector_roi != (0.0, 0.0, 1.0, 1.0),
                class_counts=Counter(obs.token_type for obs in observations),
            )
            snapshot = PipelineSnapshot(
                frame=frame,
                observations=tuple(observations),
                frame_index=frame_index,
                captured_at=captured_at,
                processed_at=processed_at,
                capture_ms=capture_ms,
                process_ms=process_ms,
                captured_frames=self._capture_index,
                processed_frames=frame_index,
                skipped_frames=skipped,
                missed_frames=max(metrics.missed_frames, skipped),
                metrics=metrics,
            )
            with self._lock:
                self._latest = snapshot
            if self.on_snapshot is not None:
                try:
                    self.on_snapshot(snapshot)
                except Exception:
                    pass


__all__ = ["LatestFramePipeline", "PipelineSnapshot"]
