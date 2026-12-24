"""Manual annotation session for building labelled real-frame datasets.

A session directory contains:

* ``images/`` — saved source frames;
* ``annotated/`` — annotated PNG copies;
* ``annotations.json`` — evaluation-compatible ground truth
  (``{"images": [{"file": "images/...png", "objects": [...]}]}``) plus
  detector candidates for review.

Detector predictions are never treated as ground truth until the user marks
them accepted/relabelled or adds missed objects manually.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from .annotate import annotate_frame
from .image_io import imwrite
from .models import Observation


@dataclass
class AnnotationFrame:
    index: int
    file: str
    annotated_file: str | None
    width: int
    height: int
    predictions: list[dict[str, Any]] = field(default_factory=list)
    objects: list[dict[str, Any]] = field(default_factory=list)
    source_frame: str | None = None
    accepted: list[int] = field(default_factory=list)
    rejected: list[int] = field(default_factory=list)
    annotated_with_source: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "annotated_file": self.annotated_file,
            "width": self.width,
            "height": self.height,
            "predictions": self.predictions,
            "objects": self.objects,
            "source_frame": self.source_frame,
        }


def _prediction_dict(obs: Any) -> dict[str, Any]:
    if isinstance(obs, Mapping):
        data = dict(obs)
        data.setdefault("status", "candidate")
        return data
    if hasattr(obs, "to_dict"):
        return obs.to_dict()
    return {"token_type": str(obs), "bbox": [0, 0, 1, 1], "confidence": 0.0}


class AnnotationSession:
    """Editable dataset builder persisted as ``annotations.json``."""

    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory)
        self.images_dir = self.directory / "images"
        self.annotated_dir = self.directory / "annotated"
        self.annotation_path = self.directory / "annotations.json"
        self.frames: list[AnnotationFrame] = []
        self.load()

    # ------------------------------------------------------------------ persistence
    def load(self) -> None:
        if not self.annotation_path.is_file():
            return
        try:
            payload = json.loads(self.annotation_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        entries = payload.get("images", []) if isinstance(payload, Mapping) else []
        loaded: list[AnnotationFrame] = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, Mapping):
                continue
            try:
                file_name = str(entry.get("file", ""))
                objects = [dict(item) for item in entry.get("objects", []) if isinstance(item, Mapping)]
                predictions = [dict(item) for item in entry.get("predictions", []) if isinstance(item, Mapping)]
                loaded.append(
                    AnnotationFrame(
                        index=index,
                        file=file_name,
                        annotated_file=entry.get("annotated_file"),
                        width=int(entry.get("width", 0)),
                        height=int(entry.get("height", 0)),
                        predictions=predictions,
                        objects=objects,
                    )
                )
            except Exception:
                continue
        self.frames = loaded

    def save(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "kind": "phoenix_annotation_dataset",
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "images": [
                {
                    "file": frame.file,
                    "objects": frame.objects,
                    "predictions": frame.predictions,
                    "annotated_file": frame.annotated_file,
                    "width": frame.width,
                    "height": frame.height,
                }
                for frame in self.frames
            ],
        }
        tmp = self.annotation_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.annotation_path)
        return self.annotation_path

    def export_evaluation_dataset(self, path: Path | str) -> Path:
        target = Path(path)
        payload = {
            "schema_version": 1,
            "images": [{"file": frame.file, "objects": frame.objects} for frame in self.frames],
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    # ------------------------------------------------------------------ frames
    def add_frame(
        self,
        image_bgr: np.ndarray,
        detections: Sequence[Any] = (),
        *,
        name: str | None = None,
        save_annotated: bool = True,
        display_names: Mapping[str, str] | None = None,
        status_labels: Mapping[str, str] | None = None,
        highlight_bbox: tuple[int, int, int, int] | None = None,
    ) -> AnnotationFrame:
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.annotated_dir.mkdir(parents=True, exist_ok=True)
        index = len(self.frames) + 1
        stem = name or f"frame_{index:04d}_{time.strftime('%Y%m%d_%H%M%S')}"
        stem = Path(stem).stem
        source_name = f"{stem}.png"
        source_path = self.images_dir / source_name
        if not imwrite(source_path, image_bgr):
            raise OSError(f"cannot write source frame: {source_path}")
        annotated_rel: str | None = None
        if save_annotated:
            annotated = annotate_frame(
                image_bgr,
                [obs for obs in detections],
                display_names=display_names,
                status_labels=status_labels,
                highlight_bbox=highlight_bbox,
            )
            annotated_path = self.annotated_dir / f"{stem}_annotated.png"
            if imwrite(annotated_path, annotated):
                annotated_rel = f"annotated/{annotated_path.name}"
        predictions = [_prediction_dict(obs) for obs in detections]
        height, width = image_bgr.shape[:2]
        frame = AnnotationFrame(
            index=index,
            file=f"images/{source_name}",
            annotated_file=annotated_rel,
            width=int(width),
            height=int(height),
            predictions=predictions,
            objects=[],
        )
        self.frames.append(frame)
        return frame

    def latest(self) -> AnnotationFrame | None:
        return self.frames[-1] if self.frames else None

    # ------------------------------------------------------------------ editing
    def _frame_for(self, frame: AnnotationFrame | int | None) -> AnnotationFrame:
        if isinstance(frame, AnnotationFrame):
            return frame
        if frame is None:
            latest = self.latest()
            if latest is None:
                raise ValueError("annotation session has no frames")
            return latest
        if not 0 <= int(frame) < len(self.frames):
            raise ValueError(f"frame index out of range: {frame}")
        return self.frames[int(frame)]

    def _prediction_for(self, frame: AnnotationFrame, prediction_index: int) -> dict[str, Any]:
        if not 0 <= int(prediction_index) < len(frame.predictions):
            raise ValueError(f"prediction index out of range: {prediction_index}")
        return frame.predictions[int(prediction_index)]

    def accept_detection(self, prediction_index: int, *, token_type: str | None = None, frame: AnnotationFrame | int | None = None) -> dict[str, Any]:
        target = self._frame_for(frame)
        prediction = self._prediction_for(target, prediction_index)
        label = token_type or str(prediction.get("token_type"))
        obj = {
            "token_type": label,
            "bbox": list(prediction.get("bbox", [0, 0, 1, 1])),
            "verified": True,
            "source": "relabelled" if token_type and token_type != prediction.get("token_type") else "detector",
            "confidence": float(prediction.get("confidence", 0.0) or 0.0),
        }
        target.objects.append(obj)
        if int(prediction_index) not in target.accepted:
            target.accepted.append(int(prediction_index))
        if int(prediction_index) in target.rejected:
            target.rejected.remove(int(prediction_index))
        return obj

    def reject_detection(self, prediction_index: int, *, frame: AnnotationFrame | int | None = None) -> None:
        target = self._frame_for(frame)
        self._prediction_for(target, prediction_index)
        if int(prediction_index) not in target.rejected:
            target.rejected.append(int(prediction_index))

    def relabel_detection(self, prediction_index: int, token_type: str, *, frame: AnnotationFrame | int | None = None) -> dict[str, Any]:
        if not isinstance(token_type, str) or not token_type.strip():
            raise ValueError("token_type must be a non-empty string")
        return self.accept_detection(prediction_index, token_type=token_type.strip(), frame=frame)

    def add_manual_object(self, token_type: str, bbox: Sequence[float], *, frame: AnnotationFrame | int | None = None) -> dict[str, Any]:
        if not isinstance(token_type, str) or not token_type.strip():
            raise ValueError("token_type must be a non-empty string")
        x, y, w, h = (int(round(float(value))) for value in bbox)
        if w <= 0 or h <= 0 or x < 0 or y < 0:
            raise ValueError("manual bbox must have non-negative origin and positive size")
        target = self._frame_for(frame)
        obj = {
            "token_type": token_type.strip(),
            "bbox": [x, y, w, h],
            "verified": True,
            "source": "manual",
        }
        target.objects.append(obj)
        return obj

    def remove_object(self, object_index: int, *, frame: AnnotationFrame | int | None = None) -> None:
        target = self._frame_for(frame)
        if not 0 <= int(object_index) < len(target.objects):
            raise ValueError(f"object index out of range: {object_index}")
        del target.objects[int(object_index)]


__all__ = ["AnnotationFrame", "AnnotationSession"]
