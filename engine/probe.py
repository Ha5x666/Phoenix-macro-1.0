"""Safe real-screen diagnostic: capture + vision only, never sends input.

Use this to check whether MSS can see the game window and whether the OpenCV
templates match anything on the real screen before allowing real controller
input in an allowed test environment.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from capture.errors import CaptureUnavailableError, FocusMonitorError
from capture.focus import FocusMonitor, create_focus_monitor
from capture.models import Frame
from capture.sources import CaptureSource, MSSScreenCapture, normalize_region
from config.catalog import Catalog
from config.models import Profile, normalize_profile, validate_profile
from vision.annotate import annotate_frame
from vision.detectors import TemplateTokenDetector
from vision.diagnostics import DiagnosticRecorder
from vision.image_io import imwrite
from vision.metrics import VisionMetricsTracker
from vision.models import Observation


@dataclass
class ProbeResult:
    frames: int = 0
    frames_with_detections: int = 0
    total_detections: int = 0
    unique_tokens: dict[str, int] = field(default_factory=dict)
    focus_lost: bool = False
    snapshot_path: str | None = None
    error: str | None = None
    elapsed_s: float = 0.0
    diagnostics_dir: str | None = None
    missed_frames: int = 0


def run_probe(
    *,
    catalog: Catalog,
    profile: Profile,
    region=None,
    window_title: str | None = None,
    duration_s: float = 10.0,
    frame_interval_s: float = 0.35,
    snapshot_path: str | Path | None = None,
    startup_grace_s: float = 0.0,
    record_dir: str | Path | None = None,
    save_source_frames: bool = False,
    save_annotated_frames: bool = False,
    perf_clock: Callable[[], float] = time.perf_counter,
    capture: CaptureSource | None = None,
    detector: TemplateTokenDetector | None = None,
    focus_monitor: FocusMonitor | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    output: Callable[[str], None] = print,
) -> ProbeResult:
    """Capture frames and report recognised templates; no Controller is created."""
    if duration_s <= 0:
        raise ValueError("duration_s must be positive")
    if frame_interval_s <= 0:
        raise ValueError("frame_interval_s must be positive")
    if startup_grace_s < 0:
        raise ValueError("startup_grace_s must not be negative")
    profile = validate_profile(normalize_profile(profile, catalog), catalog)
    result = ProbeResult()
    probe_log_lines: list[dict] = []
    raw_output = output

    def emit(line: str) -> None:
        probe_log_lines.append({"wall_time": time.time(), "message": str(line)})
        raw_output(line)

    output = emit

    if capture is None:
        capture = MSSScreenCapture(region=normalize_region(region))
    if detector is None:
        detector = TemplateTokenDetector.from_catalog(
            catalog,
            confidence_threshold=profile.confidence_threshold,
            scales=tuple(profile.detection_scales),
        )
    if focus_monitor is None:
        try:
            focus_monitor = create_focus_monitor(window_title)
        except FocusMonitorError as exc:
            result.error = str(exc)
            return result

    target_snapshot = Path(snapshot_path) if snapshot_path is not None else None
    if target_snapshot is not None and target_snapshot.suffix.lower() != ".png":
        target_snapshot = target_snapshot.with_suffix(".png")

    template_count = getattr(detector, "template_count", None)
    if template_count is None:
        template_count = len(catalog.token_order)
    metrics_tracker = VisionMetricsTracker(
        threshold=profile.confidence_threshold,
        template_count=int(template_count),
        clock=clock,
    )
    recorder: DiagnosticRecorder | None = None
    if record_dir is not None:
        recorder = DiagnosticRecorder(
            record_dir,
            save_source_frames=save_source_frames,
            save_annotated_frames=save_annotated_frames,
        ).open(
            metadata={
                "source": "probe",
                "profile": profile.name,
                "threshold": profile.confidence_threshold,
                "scales": list(profile.detection_scales),
                "region": list(region) if region is not None else None,
                "window_title": window_title,
                "sample_interval_s": frame_interval_s,
            }
        )
        result.diagnostics_dir = str(recorder.directory)

    started_at = float(clock())
    grace_deadline = started_at + float(startup_grace_s)
    active_started_at: float | None = None
    waiting_reported = False
    counter: Counter[str] = Counter()
    best_frame: Frame | None = None
    best_observations: list[Observation] = []
    first_frame: Frame | None = None

    try:
        while True:
            now = float(clock())
            if active_started_at is not None and now - active_started_at >= duration_s - 1e-9:
                break
            try:
                focused = bool(focus_monitor.has_focus())
            except Exception as exc:
                result.error = f"focus monitor error: {exc}"
                break
            if not focused:
                # Startup grace: let the user switch from the terminal to the game
                # window.  Duration starts only when focus is acquired.
                if (
                    active_started_at is None
                    and startup_grace_s > 0
                    and now + 1e-9 < grace_deadline
                ):
                    if not waiting_reported:
                        waiting_reported = True
                        remaining_ms = max(0, int(round((grace_deadline - now) * 1000)))
                        output(
                            f"WAITING FOR FOCUS: switch to the game window within {remaining_ms} ms "
                            f"({focus_monitor.describe()})"
                        )
                    sleep_fn(min(0.2, max(0.0, grace_deadline - now)))
                    continue
                result.focus_lost = True
                output(f"FOCUS LOST: {focus_monitor.describe()}")
                break
            if active_started_at is None:
                active_started_at = now
                if waiting_reported:
                    output("FOCUS ACQUIRED: starting probe")
            capture_started = perf_clock()
            try:
                available = bool(capture.is_available())
                if not available:
                    raise CaptureUnavailableError("capture source is unavailable")
                frame = capture.grab()
                if not isinstance(frame, Frame):
                    raise CaptureUnavailableError("capture returned an invalid frame")
            except CaptureUnavailableError as exc:
                result.error = str(exc)
                output(f"CAPTURE UNAVAILABLE: {exc}")
                break
            capture_s = perf_clock() - capture_started

            frame.timestamp = float(clock())
            result.frames += 1
            if first_frame is None:
                first_frame = frame
            vision_started = perf_clock()
            observations = detector.detect(frame)
            process_s = perf_clock() - vision_started
            metrics = metrics_tracker.record(
                capture_s=capture_s,
                process_s=process_s,
                resolution=(frame.width, frame.height),
                detected_count=len(observations),
                now=frame.timestamp,
                interval_s=frame_interval_s,
            )
            result.missed_frames = metrics.missed_frames
            if recorder is not None:
                recorder.record_frame(
                    frame_index=result.frames,
                    frame=frame,
                    observations=observations,
                    timestamp=frame.timestamp,
                    metrics=metrics,
                )
            if observations:
                result.frames_with_detections += 1
                result.total_detections += len(observations)
                counter.update(obs.token_type for obs in observations)
                summary = ", ".join(
                    f"{obs.token_type} {obs.confidence:.2f}@({obs.center[0]:.0f},{obs.center[1]:.0f})"
                    for obs in observations
                )
                output(f"[frame {result.frames}] {len(observations)} detected: {summary}")
                if len(observations) > len(best_observations):
                    best_frame = frame
                    best_observations = list(observations)
            else:
                output(f"[frame {result.frames}] no recognised tokens")

            assert active_started_at is not None
            remaining = duration_s - (float(clock()) - active_started_at)
            if remaining <= 1e-9:
                break
            sleep_fn(min(frame_interval_s, remaining))
    finally:
        if recorder is not None:
            try:
                recorder.close(
                    stats={
                        "frames": result.frames,
                        "frames_with_detections": result.frames_with_detections,
                        "total_detections": result.total_detections,
                        "unique_tokens": dict(result.unique_tokens),
                    },
                    extra={
                        "focus_lost": result.focus_lost,
                        "error": result.error,
                        "frames": result.frames,
                    },
                    journal_entries=probe_log_lines,
                )
            except Exception:
                pass
        try:
            capture.close()
        except Exception:
            pass

    result.elapsed_s = max(0.0, float(clock()) - started_at)
    result.unique_tokens = dict(sorted(counter.items()))
    if target_snapshot is not None:
        frame_to_save = best_frame or first_frame
        if frame_to_save is not None:
            annotated = annotate_frame(frame_to_save.image, best_observations)
            target_snapshot.parent.mkdir(parents=True, exist_ok=True)
            if imwrite(target_snapshot, annotated):
                result.snapshot_path = str(target_snapshot)
            else:
                result.error = f"cannot write snapshot: {target_snapshot}"
    return result


__all__ = ["ProbeResult", "run_probe"]
