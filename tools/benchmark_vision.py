"""Reproducible headless benchmark for the OpenCV token detector.

Usage (from repository root):
    python tools/benchmark_vision.py
    python tools/benchmark_vision.py --width 1920 --height 1080 --frames 25

The benchmark uses synthetic frames; it measures detector speed only and does
not claim real-game recognition accuracy.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from capture import Frame  # noqa: E402
from config import Catalog  # noqa: E402
from engine.simulation import SyntheticWorld  # noqa: E402
from tests.helpers import paste_token, textured_background  # noqa: E402
from vision import TemplateTokenDetector  # noqa: E402


def _benchmark_1920(catalog: Catalog, args: argparse.Namespace) -> int:
    image = textured_background(args.width, args.height, seed=5)
    token_path = catalog.token_path("blue_bomb")
    if "blue_bomb" in catalog.tokens:
        paste_token(image, token_path, 500, 400, scale=0.75)
    profile = catalog.default_profile()
    detector = TemplateTokenDetector.from_catalog(
        catalog,
        confidence_threshold=profile.confidence_threshold,
        scales=tuple(profile.detection_scales),
        tracking=True,
        full_scan_interval=args.full_scan_interval,
        roi=(0.05, 0.12, 0.90, 0.78) if args.roi else None,
        exclude_regions=((0.0, 0.0, 1.0, 0.08),) if args.roi else None,
    )
    frame = Frame(image=image, timestamp=0.0)
    timings: list[float] = []
    full_scan_timings: list[float] = []
    tracked_timings: list[float] = []
    scans_before = detector.full_scans
    for index in range(args.frames):
        started = time.perf_counter()
        observations = detector.detect(frame)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        timings.append(elapsed_ms)
        if detector.full_scans > scans_before:
            scans_before = detector.full_scans
            full_scan_timings.append(elapsed_ms)
        else:
            tracked_timings.append(elapsed_ms)
    mean_ms = statistics.mean(timings)
    median_ms = statistics.median(timings)
    print(
        f"resolution={args.width}x{args.height} templates={len(catalog.token_order)} "
        f"scales={tuple(profile.detection_scales)} threshold={profile.confidence_threshold} "
        f"tracking=True full_scan_interval={args.full_scan_interval} "
        f"roi={'0.05,0.12,0.90,0.78' if args.roi else 'full_frame'} frames={args.frames}"
    )
    print(
        f"mean_ms={mean_ms:.1f} median_ms={median_ms:.1f} mean_fps={1000.0 / mean_ms if mean_ms > 0 else 0:.1f} "
        f"full_scans={detector.full_scans} tracked_matches={detector.tracked_matches} detected={len(observations)}"
    )
    if full_scan_timings:
        print(f"full_scan_ms avg={statistics.mean(full_scan_timings):.1f} max={max(full_scan_timings):.1f} count={len(full_scan_timings)}")
    if tracked_timings:
        print(f"tracked_ms avg={statistics.mean(tracked_timings):.1f} max={max(tracked_timings):.1f} count={len(tracked_timings)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phoenix Macro OpenCV benchmark")
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--frames", type=int, default=25)
    parser.add_argument("--full-scan-interval", type=int, default=10)
    parser.add_argument("--roi", action="store_true", help="apply the example ROI + HUD exclusion region")
    parser.add_argument("--legacy-small", action="store_true", help="also run the old 640x360 synthetic-world loop")
    args = parser.parse_args(argv)

    catalog = Catalog.load()
    if args.width <= 0 or args.height <= 0 or args.frames <= 0:
        print("error: width, height and frames must be positive", file=sys.stderr)
        return 2
    _benchmark_1920(catalog, args)

    if args.legacy_small:
        threshold = catalog.default_profile().confidence_threshold
        scales = tuple(catalog.default_profile().detection_scales)
        started = time.perf_counter()
        detector = TemplateTokenDetector.from_catalog(catalog, confidence_threshold=threshold, scales=scales)
        load_s = time.perf_counter() - started
        print(f"templates={len(catalog.token_order)} scaled={detector._matcher.scaled_count}")
        print(f"scales={scales} threshold={threshold} load_s={load_s:.3f}")
        for score in range(3):
            world = SyntheticWorld(catalog)
            for _ in range(score):
                tokens = world.snapshot_tokens()
                if not tokens:
                    break
                world.click_at(*tokens[0]["center"])
            timings = []
            detections = []
            for _ in range(3):
                t0 = time.perf_counter()
                observations = detector.detect(world.frame())
                timings.append(time.perf_counter() - t0)
                detections = observations
            timings_sorted = sorted(timings)
            print(
                f"hud_state={score} frame={world.width}x{world.height} "
                f"detect_median_s={timings_sorted[len(timings_sorted) // 2]:.3f} "
                f"detected={[o.token_type for o in detections]}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
