"""Evaluate token recognition quality on a labelled dataset (offline).

Usage (from repository root):

    python tools/evaluate_vision.py --dataset dataset/labels.json
    python tools/evaluate_vision.py --dataset dataset/labels.json --profile profiles/default.json --output report.json
    python tools/evaluate_vision.py --dataset labels.json --threshold 0.90 --scales 0.75,1.0

Dataset format::

    {
      "images": [
        {
          "file": "frame_0001.png",
          "objects": [{"token_type": "blue_bomb", "bbox": [x, y, w, h]}]
        }
      ]
    }

Paths are relative to the dataset JSON.  The tool only runs capture-free
OpenCV detection on saved frames; it never touches the game or sends input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Catalog  # noqa: E402
from config.models import normalize_profile, validate_profile  # noqa: E402
from config.profile_store import ProfileStore  # noqa: E402
from vision.detectors import TemplateTokenDetector  # noqa: E402
from vision.evaluation import evaluate_annotation_file  # noqa: E402


def parse_scales(value: str | None) -> tuple[float, ...] | None:
    if not value:
        return None
    parts = [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("scales must not be empty")
    try:
        scales = tuple(float(part) for part in parts)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("scales must be comma-separated numbers") from exc
    if any(scale <= 0 or scale > 4.0 for scale in scales):
        raise argparse.ArgumentTypeError("scales must be within (0, 4]")
    return scales


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate Phoenix Macro token recognition on labelled frames")
    parser.add_argument("--dataset", required=True, help="annotation JSON file")
    parser.add_argument("--profile", help="profile JSON path or profile name (optional)")
    parser.add_argument("--profiles-dir", help="profiles directory (default: user data / profiles)")
    parser.add_argument("--threshold", type=float, help="override confidence threshold for this evaluation only")
    parser.add_argument("--scales", help="override template scales, e.g. 0.75,1.0 (evaluation only)")
    parser.add_argument("--iou", type=float, default=0.5, help="IoU threshold for a matched detection (default 0.5)")
    parser.add_argument("--output", help="write the JSON report to this path")
    parser.add_argument("--verbose", action="store_true", help="print per-frame results")
    args = parser.parse_args(argv)

    catalog = Catalog.load()
    store = ProfileStore(args.profiles_dir, catalog)
    if args.profile:
        candidate = Path(args.profile)
        profile = store.load_file(candidate) if candidate.is_file() else store.load(args.profile)
    else:
        profile = catalog.default_profile()
    if args.threshold is not None:
        if not 0.0 < args.threshold <= 1.0:
            print("error: --threshold must be within (0, 1]", file=sys.stderr)
            return 2
        profile.confidence_threshold = float(args.threshold)
    scales = parse_scales(args.scales)
    if scales is not None:
        profile.detection_scales = list(scales)
    try:
        profile = validate_profile(normalize_profile(profile, catalog), catalog)
    except Exception as exc:
        print(f"error: invalid profile/settings: {exc}", file=sys.stderr)
        return 2

    detector = TemplateTokenDetector.from_catalog(
        catalog,
        confidence_threshold=profile.confidence_threshold,
        scales=tuple(profile.detection_scales),
    )
    try:
        report = evaluate_annotation_file(
            detector,
            args.dataset,
            iou_threshold=args.iou,
            show_progress=args.verbose,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    payload = report.to_dict()
    print(
        f"images={payload['images_processed']} tp={payload['tp']} fp={payload['fp']} fn={payload['fn']} "
        f"precision={payload['precision']:.4f} recall={payload['recall']:.4f} f1={payload['f1']:.4f} "
        f"threshold={profile.confidence_threshold} scales={tuple(profile.detection_scales)} "
        f"mean_ms={payload['processing'].get('mean_ms', 0.0)} fps={payload['processing'].get('fps', 0.0)}"
    )
    if args.output:
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"report={target}")
    if payload["errors"]:
        for error in payload["errors"]:
            print(f"warning: {error}", file=sys.stderr)
        return 2
    return 0 if payload["images_processed"] > 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
