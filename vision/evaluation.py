"""Offline recognition quality evaluation on labelled real frames.

Dataset format (JSON)::

    {
      "images": [
        {
          "file": "frame_0001.png",
          "objects": [
            {"token_type": "blue_bomb", "bbox": [x, y, width, height]}
          ]
        }
      ]
    }

Paths are resolved relative to the dataset file.  A top-level list of image
objects is also accepted.  Matching is one-to-one per frame and token type,
using IoU >= ``iou_threshold``.  Network access and game access are never used.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from capture.models import Frame
from vision.image_io import imread
from vision.models import Observation


@dataclass(frozen=True)
class GroundTruthObject:
    token_type: str
    bbox: tuple[int, int, int, int]

    def to_dict(self) -> dict[str, Any]:
        return {"token_type": self.token_type, "bbox": list(self.bbox)}


@dataclass(frozen=True)
class EvaluationImage:
    file: str
    objects: tuple[GroundTruthObject, ...] = ()
    width: int | None = None
    height: int | None = None


@dataclass
class EvaluationReport:
    images: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    tp: int = 0
    fp: int = 0
    fn: int = 0
    iou_threshold: float = 0.5
    per_class: dict[str, dict[str, float]] = field(default_factory=dict)
    processing: dict[str, float] = field(default_factory=dict)
    confusion_matrix: dict[str, dict[str, int]] = field(default_factory=dict)
    ground_truth_total: int = 0
    prediction_total: int = 0

    @property
    def precision(self) -> float:
        denominator = self.tp + self.fp
        return float(self.tp) / float(denominator) if denominator > 0 else 0.0

    @property
    def recall(self) -> float:
        denominator = self.tp + self.fn
        return float(self.tp) / float(denominator) if denominator > 0 else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2.0 * p * r / (p + r) if (p + r) > 0 else 0.0

    @property
    def false_positives(self) -> int:
        return self.fp

    @property
    def missed(self) -> int:
        return self.fn

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "images_processed": len([item for item in self.images if not item.get("error")]),
            "errors": list(self.errors),
            "ground_truth_total": self.ground_truth_total,
            "prediction_total": self.prediction_total,
            "tp": self.tp,
            "fp": self.fp,
            "fn": self.fn,
            "false_positives": self.fp,
            "missed": self.fn,
            "precision": round(self.precision, 6),
            "recall": round(self.recall, 6),
            "f1": round(self.f1, 6),
            "f1_score": round(self.f1, 6),
            "iou_threshold": self.iou_threshold,
            "per_class": {
                name: {
                    "tp": int(values["tp"]),
                    "fp": int(values["fp"]),
                    "fn": int(values["fn"]),
                    "ground_truth": int(values["ground_truth"]),
                    "predicted": int(values["predicted"]),
                    "precision": round(float(values["precision"]), 6),
                    "recall": round(float(values["recall"]), 6),
                    "f1": round(float(values["f1"]), 6),
                }
                for name, values in sorted(self.per_class.items())
            },
            "processing": dict(self.processing),
            "confusion_matrix": {
                gt: dict(sorted(row.items())) for gt, row in sorted(self.confusion_matrix.items())
            },
            "images": list(self.images),
        }


def _bbox_iou(a: Sequence[float], b: Sequence[float]) -> float:
    ax, ay, aw, ah = (float(v) for v in a)
    bx, by, bw, bh = (float(v) for v in b)
    x0 = max(ax, bx)
    y0 = max(ay, by)
    x1 = min(ax + aw, bx + bw)
    y1 = min(ay + ah, by + bh)
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    if inter <= 0.0:
        return 0.0
    union = max(0.0, aw) * max(0.0, ah) + max(0.0, bw) * max(0.0, bh) - inter
    return inter / union if union > 0 else 0.0


def _parse_bbox(value: Any, context: str) -> tuple[int, int, int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError(f"{context}: bbox must be [x, y, width, height]")
    try:
        x, y, width, height = (int(round(float(component))) for component in value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{context}: bbox values must be numbers") from exc
    if width <= 0 or height <= 0:
        raise ValueError(f"{context}: bbox width and height must be positive")
    return (x, y, width, height)


def load_annotation_file(path: Path | str) -> list[EvaluationImage]:
    """Load and validate a labelled dataset annotation JSON file."""
    annotation_path = Path(path)
    try:
        raw = json.loads(annotation_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read annotation dataset {annotation_path}: {exc}") from exc
    if isinstance(raw, Mapping):
        entries = raw.get("images")
    else:
        entries = raw
    if not isinstance(entries, list):
        raise ValueError("annotation dataset must contain an 'images' list")
    images: list[EvaluationImage] = []
    for index, item in enumerate(entries):
        context = f"images[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{context} must be an object")
        file_name = item.get("file") or item.get("image") or item.get("path")
        if not isinstance(file_name, str) or not file_name.strip():
            raise ValueError(f"{context}.file must be a non-empty string")
        raw_objects = item.get("objects", [])
        if not isinstance(raw_objects, list):
            raise ValueError(f"{context}.objects must be a list")
        objects: list[GroundTruthObject] = []
        for object_index, raw_object in enumerate(raw_objects):
            obj_context = f"{context}.objects[{object_index}]"
            if not isinstance(raw_object, Mapping):
                raise ValueError(f"{obj_context} must be an object")
            token_type = raw_object.get("token_type") or raw_object.get("label") or raw_object.get("token")
            if not isinstance(token_type, str) or not token_type.strip():
                raise ValueError(f"{obj_context}.token_type must be a non-empty string")
            objects.append(
                GroundTruthObject(
                    token_type=token_type.strip(),
                    bbox=_parse_bbox(raw_object.get("bbox"), obj_context),
                )
            )
        width = item.get("width")
        height = item.get("height")
        images.append(
            EvaluationImage(
                file=file_name.strip(),
                objects=tuple(objects),
                width=int(width) if width is not None else None,
                height=int(height) if height is not None else None,
            )
        )
    return images


def _match_frame(
    ground_truth: Sequence[GroundTruthObject],
    predictions: Sequence[Observation],
    iou_threshold: float,
) -> tuple[int, int, int, list[dict[str, Any]], list[dict[str, Any]]]:
    unmatched_predictions = set(range(len(predictions)))
    pairs: list[dict[str, Any]] = []
    missed: list[dict[str, Any]] = []
    tp = fp = fn = 0
    for gt_index, gt in enumerate(ground_truth):
        best_index = -1
        best_iou = 0.0
        for pred_index in unmatched_predictions:
            prediction = predictions[pred_index]
            if prediction.token_type != gt.token_type:
                continue
            iou = _bbox_iou(gt.bbox, prediction.bbox)
            if iou + 1e-12 >= iou_threshold and iou > best_iou:
                best_iou = iou
                best_index = pred_index
        if best_index >= 0:
            unmatched_predictions.discard(best_index)
            tp += 1
            prediction = predictions[best_index]
            pairs.append(
                {
                    "ground_truth": gt.to_dict(),
                    "prediction": prediction.to_dict(),
                    "iou": round(best_iou, 4),
                }
            )
        else:
            fn += 1
            missed.append(gt.to_dict())
    false_positives = [predictions[index].to_dict() for index in sorted(unmatched_predictions)]
    fp = len(false_positives)
    return tp, fp, fn, pairs, missed


def _confusion_for_frame(
    ground_truth: Sequence[GroundTruthObject],
    predictions: Sequence[Observation],
    iou_threshold: float,
) -> dict[str, dict[str, int]]:
    """Confusion matrix by best overlapping box regardless of predicted class."""
    remaining = set(range(len(predictions)))
    matrix: dict[str, dict[str, int]] = {}
    for gt in ground_truth:
        best_index = -1
        best_iou = 0.0
        for index in remaining:
            iou = _bbox_iou(gt.bbox, predictions[index].bbox)
            if iou > best_iou:
                best_iou = iou
                best_index = index
        key = "<missed>"
        if best_index >= 0 and best_iou + 1e-12 >= iou_threshold:
            key = predictions[best_index].token_type
            remaining.discard(best_index)
        row = matrix.setdefault(gt.token_type, {})
        row[key] = row.get(key, 0) + 1
    for index in remaining:
        row = matrix.setdefault("<false_positive>", {})
        key = predictions[index].token_type
        row[key] = row.get(key, 0) + 1
    return matrix


def evaluate_detector(
    detector: Any,
    images: Sequence[EvaluationImage],
    *,
    base_dir: Path | str | None = None,
    iou_threshold: float = 0.5,
    show_progress: bool = False,
) -> EvaluationReport:
    """Run ``detector.detect(frame)`` on labelled images and compute metrics."""
    if not 0.0 < float(iou_threshold) <= 1.0:
        raise ValueError("iou_threshold must be within (0, 1]")
    base = Path(base_dir) if base_dir is not None else Path(".")
    report = EvaluationReport(iou_threshold=float(iou_threshold))
    per_class: dict[str, dict[str, float]] = {}

    def bucket(token_type: str) -> dict[str, float]:
        return per_class.setdefault(
            token_type,
            {"tp": 0.0, "fp": 0.0, "fn": 0.0, "ground_truth": 0.0, "predicted": 0.0},
        )

    timings_ms: list[float] = []
    for item in images:
        image_path = Path(item.file)
        if not image_path.is_absolute():
            image_path = base / image_path
        image = imread(image_path, 1)
        if image is None:
            message = f"cannot read image: {image_path}"
            report.errors.append(message)
            report.images.append({"file": item.file, "error": message})
            continue
        frame = Frame(image=np.ascontiguousarray(image), timestamp=float(len(report.images)), source=str(image_path))
        started = time.perf_counter()
        try:
            predictions = list(detector.detect(frame))
        except Exception as exc:
            message = f"detector failed on {item.file}: {exc}"
            report.errors.append(message)
            report.images.append({"file": item.file, "error": message})
            continue
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        timings_ms.append(elapsed_ms)
        predictions = [obs for obs in predictions if isinstance(obs, Observation)]
        tp, fp, fn, pairs, missed = _match_frame(item.objects, predictions, float(iou_threshold))
        report.tp += tp
        report.fp += fp
        report.fn += fn
        report.ground_truth_total += len(item.objects)
        report.prediction_total += len(predictions)
        unmatched_predictions = _unmatched_prediction_dicts(item.objects, predictions, float(iou_threshold))
        frame_confusion = _confusion_for_frame(item.objects, predictions, float(iou_threshold))
        for gt_label, row in frame_confusion.items():
            target_row = report.confusion_matrix.setdefault(gt_label, {})
            for pred_label, count in row.items():
                target_row[pred_label] = target_row.get(pred_label, 0) + int(count)
        for gt in item.objects:
            bucket(gt.token_type)["ground_truth"] += 1
        for pair in pairs:
            bucket(str(pair["ground_truth"]["token_type"]))["tp"] += 1
        for missed_object in missed:
            bucket(str(missed_object["token_type"]))["fn"] += 1
        for prediction in predictions:
            bucket(prediction.token_type)["predicted"] += 1
        for false_positive in unmatched_predictions:
            bucket(str(false_positive["token_type"]))["fp"] += 1
        report.images.append(
            {
                "file": item.file,
                "width": int(frame.width),
                "height": int(frame.height),
                "ground_truth": [gt.to_dict() for gt in item.objects],
                "predictions": [obs.to_dict() for obs in predictions],
                "matched": pairs,
                "missed": missed,
                "false_positives": unmatched_predictions,
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "processing_ms": round(elapsed_ms, 4),
            }
        )
        if show_progress:
            print(f"evaluated {item.file}: tp={tp} fp={fp} fn={fn} ms={elapsed_ms:.2f}")

    # Per-class precision/recall/F1.
    for token_type, values in per_class.items():
        tp_c = int(values["tp"])
        fp_c = int(values["fp"])
        fn_c = int(values["fn"])
        precision_c = tp_c / (tp_c + fp_c) if (tp_c + fp_c) > 0 else 0.0
        recall_c = tp_c / (tp_c + fn_c) if (tp_c + fn_c) > 0 else 0.0
        f1_c = 2 * precision_c * recall_c / (precision_c + recall_c) if (precision_c + recall_c) > 0 else 0.0
        values["precision"] = precision_c
        values["recall"] = recall_c
        values["f1"] = f1_c
    report.per_class = per_class

    if timings_ms:
        sorted_ms = sorted(timings_ms)
        mean_ms = sum(sorted_ms) / len(sorted_ms)
        median_ms = sorted_ms[len(sorted_ms) // 2]
        p95_index = min(len(sorted_ms) - 1, max(0, math.ceil(0.95 * len(sorted_ms)) - 1))
        p95_ms = sorted_ms[p95_index]
        report.processing = {
            "frames": len(sorted_ms),
            "mean_ms": round(mean_ms, 4),
            "median_ms": round(median_ms, 4),
            "p95_ms": round(p95_ms, 4),
            "min_ms": round(sorted_ms[0], 4),
            "max_ms": round(sorted_ms[-1], 4),
            "fps": round(1000.0 / mean_ms, 2) if mean_ms > 0 else 0.0,
        }
    else:
        report.processing = {"frames": 0, "mean_ms": 0.0, "median_ms": 0.0, "p95_ms": 0.0, "fps": 0.0}
    return report


def _unmatched_prediction_dicts(
    ground_truth: Sequence[GroundTruthObject],
    predictions: Sequence[Observation],
    iou_threshold: float,
) -> list[dict[str, Any]]:
    unmatched = set(range(len(predictions)))
    for gt in ground_truth:
        best_index = -1
        best_iou = 0.0
        for pred_index in unmatched:
            prediction = predictions[pred_index]
            if prediction.token_type != gt.token_type:
                continue
            iou = _bbox_iou(gt.bbox, prediction.bbox)
            if iou + 1e-12 >= iou_threshold and iou > best_iou:
                best_iou = iou
                best_index = pred_index
        if best_index >= 0:
            unmatched.discard(best_index)
    return [predictions[index].to_dict() for index in sorted(unmatched)]


def evaluate_annotation_file(
    detector: Any,
    annotation_path: Path | str,
    *,
    iou_threshold: float = 0.5,
    show_progress: bool = False,
) -> EvaluationReport:
    path = Path(annotation_path)
    images = load_annotation_file(path)
    return evaluate_detector(
        detector,
        images,
        base_dir=path.parent,
        iou_threshold=iou_threshold,
        show_progress=show_progress,
    )


__all__ = [
    "EvaluationImage",
    "EvaluationReport",
    "GroundTruthObject",
    "evaluate_annotation_file",
    "evaluate_detector",
    "load_annotation_file",
]
