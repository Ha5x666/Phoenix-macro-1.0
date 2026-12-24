"""Live Vision session: real-screen capture + OpenCV + AI Gather target preview.

This mode never creates a controller and never sends keyboard or mouse input.
It is intended for testing screen capture, template recognition and target
selection on the real game window.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from capture.errors import CaptureUnavailableError
from capture.models import Frame
from capture.sources import CaptureSource, MSSScreenCapture, normalize_region
from config.catalog import Catalog
from config.models import Profile, normalize_profile, validate_profile
from gather.priorities import Candidate, TargetSelector, anchor_cost
from vision.detectors import TemplateTokenDetector
from vision.diagnostics import DiagnosticRecorder
from vision.metrics import VisionMetricsTracker
from vision.models import Observation, VisionError


@dataclass(frozen=True)
class LiveVisionSnapshot:
    timestamp: float
    frame: Frame | None
    observations: list[Observation] = field(default_factory=list)
    proposed: Candidate | None = None
    frame_index: int = 0
    capture_ok: bool = True
    error: str | None = None
    error_code: str | None = None
    # Performance diagnostics (capture vs OpenCV processing).
    capture_fps: float = 0.0
    process_fps: float = 0.0
    process_ms: float = 0.0
    missed_frames: int = 0
    resolution: tuple[int, int] | None = None
    template_count: int = 0
    threshold: float = 0.0


class LiveVisionSession:
    """Background capture/detect loop with a stateless AI Gather proposal."""

    def __init__(
        self,
        *,
        catalog: Catalog,
        profile: Profile,
        region=None,
        capture: CaptureSource | None = None,
        detector: TemplateTokenDetector | None = None,
        frame_interval_s: float = 0.3,
        clock: Callable[[], float] = time.monotonic,
        on_snapshot: Callable[[LiveVisionSnapshot], None] | None = None,
        on_error: Callable[[str, str], None] | None = None,
        metrics_clock: Callable[[], float] | None = None,
    ) -> None:
        if frame_interval_s <= 0:
            raise ValueError("frame_interval_s must be positive")
        self.catalog = catalog
        self.profile = validate_profile(normalize_profile(profile, catalog), catalog)
        self.region = normalize_region(region)
        self.frame_interval_s = float(frame_interval_s)
        self.clock = clock
        self._on_snapshot = on_snapshot
        self._on_error = on_error
        self.last_error_code: str | None = None
        self._perf_clock = time.perf_counter
        self._owns_capture = capture is None
        self.capture: CaptureSource = capture or MSSScreenCapture(region=self.region)
        self.detector = detector or TemplateTokenDetector.from_catalog(
            catalog,
            confidence_threshold=self.profile.confidence_threshold,
            scales=tuple(self.profile.detection_scales),
        )
        template_count = getattr(self.detector, "template_count", None)
        if template_count is None:
            template_count = len(self.catalog.token_order)
        self.metrics = VisionMetricsTracker(
            threshold=self.profile.confidence_threshold,
            template_count=int(template_count),
            clock=metrics_clock or clock,
        )
        self._recorder_lock = threading.RLock()
        self._recorders: list[DiagnosticRecorder] = []
        self.last_metrics = self.metrics.snapshot()
        self.selector = TargetSelector(
            self.profile.tokens,
            confidence_threshold=self.profile.confidence_threshold,
            stale_after_ms=self.profile.stale_after_ms,
            switch_margin=self.profile.switch_margin,
            min_switch_interval_ms=self.profile.min_switch_interval_ms,
            match_radius_px=64.0,
        )
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._frame_index = 0
        self._capture_closed = False
        self.last_snapshot: LiveVisionSnapshot | None = None
        self.last_error: str | None = None

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def _error_snapshot(self, code: str, detail: str, now: float) -> LiveVisionSnapshot:
        snapshot = LiveVisionSnapshot(
            timestamp=now,
            frame=None,
            observations=[],
            proposed=None,
            frame_index=self._frame_index,
            capture_ok=False,
            error=detail,
            error_code=code,
        )
        self.last_error = detail
        self.last_error_code = code
        self.last_snapshot = snapshot
        if self._on_error is not None:
            try:
                self._on_error(code, detail)
            except Exception:
                pass
        return snapshot

    def add_recorder(self, recorder: DiagnosticRecorder | None) -> None:
        """Attach an optional diagnostic recorder (thread-safe)."""
        if recorder is None:
            return
        with self._recorder_lock:
            if recorder not in self._recorders:
                self._recorders.append(recorder)

    def remove_recorder(self, recorder: DiagnosticRecorder | None) -> None:
        with self._recorder_lock:
            if recorder in self._recorders:
                self._recorders.remove(recorder)

    def process_once(self, now: float | None = None) -> LiveVisionSnapshot:
        """Capture one frame, detect tokens and compute the proposed target."""
        now = float(self.clock() if now is None else now)
        capture_started = self._perf_clock()
        try:
            if not self.capture.is_available():
                return self._error_snapshot("capture_unavailable", "capture source is unavailable", now)
            frame = self.capture.grab()
            if not isinstance(frame, Frame):
                return self._error_snapshot("capture_error", "capture returned an invalid frame", now)
        except CaptureUnavailableError as exc:
            return self._error_snapshot("capture_unavailable", str(exc), now)
        except Exception as exc:
            return self._error_snapshot("capture_error", f"capture failed: {exc}", now)
        capture_s = self._perf_clock() - capture_started

        frame.timestamp = now
        vision_started = self._perf_clock()
        try:
            observations = list(self.detector.detect(frame))
            for item in observations:
                if not isinstance(item, Observation):
                    raise VisionError("detector returned an invalid observation")
            observations.sort(key=lambda obs: (-obs.confidence, obs.token_type, obs.bbox))
        except Exception as exc:
            return self._error_snapshot("vision_error", f"detector failed: {exc}", now)
        process_s = self._perf_clock() - vision_started
        template_count = getattr(self.detector, "template_count", self.metrics.snapshot().template_count)
        self.metrics.configure(
            threshold=self.profile.confidence_threshold,
            template_count=int(template_count if template_count is not None else 0),
        )
        metrics = self.metrics.record(
            capture_s=capture_s,
            process_s=process_s,
            resolution=(frame.width, frame.height),
            detected_count=len(observations),
            now=now,
            interval_s=self.frame_interval_s,
        )
        self.last_metrics = metrics

        cost_fn = anchor_cost(frame.width / 2.0, frame.height / 2.0)
        selection = self.selector.select(observations, now, cost_fn, current=None)
        self._frame_index += 1
        snapshot = LiveVisionSnapshot(
            timestamp=now,
            frame=frame,
            observations=observations,
            proposed=selection.target,
            frame_index=self._frame_index,
            capture_ok=True,
            capture_fps=metrics.capture_fps,
            process_fps=metrics.process_fps,
            process_ms=metrics.process_ms,
            missed_frames=metrics.missed_frames,
            resolution=metrics.resolution,
            template_count=metrics.template_count,
            threshold=metrics.threshold,
        )
        self.last_snapshot = snapshot
        self.last_error = None
        self.last_error_code = None
        with self._recorder_lock:
            recorders = list(self._recorders)
        for recorder in recorders:
            try:
                recorder.record_frame(
                    frame_index=snapshot.frame_index,
                    frame=frame,
                    observations=observations,
                    proposed=selection.target,
                    timestamp=now,
                    metrics=metrics,
                )
            except Exception:
                pass
        if self._on_snapshot is not None:
            try:
                self._on_snapshot(snapshot)
            except Exception:
                pass
        return snapshot

    def _run(self) -> None:
        while not self._stop_event.is_set():
            snapshot = self.process_once()
            if not snapshot.capture_ok:
                break
            if self._stop_event.wait(self.frame_interval_s):
                break

    def start(self) -> None:
        with self._lock:
            if self.is_running:
                return
            if self._capture_closed:
                raise RuntimeError("LiveVisionSession уже закрыта")
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="phoenix-live-vision",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._thread = None

    def close(self) -> None:
        self.stop()
        with self._lock:
            if not self._capture_closed:
                self._capture_closed = True
                try:
                    self.capture.close()
                except Exception:
                    pass


# Explicit helper so callers/tests can assert the module has no input path.
def live_vision_sends_input() -> bool:
    return False


__all__ = [
    "LiveVisionSession",
    "LiveVisionSnapshot",
    "live_vision_sends_input",
]
