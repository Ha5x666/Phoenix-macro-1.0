"""Reproducible headless benchmark for the OpenCV token detector.

Usage (from repository root):
    python tools/benchmark_vision.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Catalog  # noqa: E402
from engine.simulation import SyntheticWorld  # noqa: E402
from vision import TemplateTokenDetector  # noqa: E402


def main() -> int:
    catalog = Catalog.load()
    threshold = catalog.default_profile().confidence_threshold
    scales = tuple(catalog.default_profile().detection_scales)
    started = time.perf_counter()
    detector = TemplateTokenDetector.from_catalog(catalog, confidence_threshold=threshold, scales=scales)
    load_s = time.perf_counter() - started
    print(f"templates={len(catalog.token_order)} scaled={detector._matcher.scaled_count}")
    print(f"scales={scales} threshold={threshold} load_s={load_s:.3f}")

    for score in range(5):
        world = SyntheticWorld(catalog)
        for _ in range(score):
            tokens = world.snapshot_tokens()
            if not tokens:
                break
            world.click_at(*tokens[0]["center"])
        image = world.frame().image
        timings = []
        detections = []
        for _ in range(3):
            t0 = time.perf_counter()
            observations = detector.detect(world.frame())
            timings.append(time.perf_counter() - t0)
            detections = observations
        timings_sorted = sorted(timings)
        print(
            f"hud_state={score} frame={image.shape[1]}x{image.shape[0]} "
            f"detect_median_s={timings_sorted[len(timings_sorted) // 2]:.3f} "
            f"detect_min_s={timings_sorted[0]:.3f} detect_max_s={timings_sorted[-1]:.3f} "
            f"detected={[o.token_type for o in detections]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
