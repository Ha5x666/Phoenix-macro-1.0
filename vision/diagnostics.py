"""Optional diagnostic session recorder: frames, detections JSONL, manifest, journal.

Writing is done by a bounded background worker queue so an enabled recording
never blocks the GUI thread.  Frames are written only when explicitly
requested; otherwise only compact JSONL records are stored.

A session directory with saved source frames contains ``replay_frames/`` that
can be passed to the existing Replay mode (``--frames <session>/replay_frames``).
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from capture.models import Frame
from vision.annotate import annotate_frame
from vision.image_io import imwrite

logger = logging.getLogger("phoenix.vision.diagnostics")


def _json_default(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _as_dict(item: Any) -> Any:
    if hasattr(item, "to_dict"):
        return item.to_dict()
    return item


def save_frame_snapshot(
    prefix: Path | str,
    frame: Frame | None,
    observations: Sequence[Any] = (),
    proposed: Any = None,
) -> tuple[Path | None, Path | None]:
    """Save the source frame and an annotated copy as PNG (synchronous)."""
    if frame is None:
        return None, None
    base = Path(prefix)
    base.parent.mkdir(parents=True, exist_ok=True)
    source_path = base.with_name(base.name + "_source.png")
    annotated_path = base.with_name(base.name + "_annotated.png")
    saved_source: Path | None = None
    saved_annotated: Path | None = None
    if imwrite(source_path, frame.image):
        saved_source = source_path
    try:
        annotated = annotate_frame(frame.image, list(observations), proposed)
        if imwrite(annotated_path, annotated):
            saved_annotated = annotated_path
    except Exception:
        logger.exception("cannot write annotated diagnostic frame")
    return saved_source, saved_annotated


class DiagnosticRecorder:
    """Background recorder for a replayable diagnostic session directory."""

    def __init__(
        self,
        directory: Path | str,
        *,
        save_source_frames: bool = False,
        save_annotated_frames: bool = False,
        queue_size: int = 64,
        max_frames: int | None = None,
    ) -> None:
        if max_frames is not None and max_frames <= 0:
            raise ValueError("max_frames must be positive or None")
        self.directory = Path(directory)
        self.save_source_frames = bool(save_source_frames)
        self.save_annotated_frames = bool(save_annotated_frames)
        self.max_frames = int(max_frames) if max_frames is not None else None
        self._queue: queue.Queue = queue.Queue(maxsize=max(1, int(queue_size)))
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._closed = False
        self._started_at: float | None = None
        self._started_iso: str | None = None
        self._settings: dict[str, Any] = {}
        self._locale: str | None = None
        # Summary is updated by the worker under _lock.
        self._frames_recorded = 0
        self._frames_with_detections = 0
        self._total_detections = 0
        self._class_counts: Counter[str] = Counter()
        self._dropped_records = 0
        self._events_recorded = 0
        self._finalized = False

    # ------------------------------------------------------------------ lifecycle
    @property
    def session_path(self) -> Path:
        return self.directory / "session.json"

    @property
    def detections_path(self) -> Path:
        return self.directory / "detections.jsonl"

    @property
    def replay_frames_dir(self) -> Path:
        return self.directory / "replay_frames"

    @property
    def annotated_frames_dir(self) -> Path:
        return self.directory / "annotated_frames"

    @property
    def is_open(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive() and not self._closed)

    def open(self, *, metadata: Mapping[str, Any] | None = None, locale: str | None = None) -> "DiagnosticRecorder":
        with self._lock:
            if self._closed:
                raise RuntimeError("DiagnosticRecorder has been closed")
            if self._thread is not None and self._thread.is_alive():
                return self
            self.directory.mkdir(parents=True, exist_ok=True)
            if self.save_source_frames:
                self.replay_frames_dir.mkdir(parents=True, exist_ok=True)
            if self.save_annotated_frames:
                self.annotated_frames_dir.mkdir(parents=True, exist_ok=True)
            self._started_at = time.time()
            self._started_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self._started_at))
            self._locale = locale
            self._settings = dict(metadata or {})
            manifest = {
                "schema_version": 1,
                "kind": "diagnostic_session",
                "tool": "Phoenix Macro",
                "started_at": self._started_iso,
                "locale": locale,
                "settings": self._settings,
                "artifacts": {
                    "detections": self.detections_path.name,
                    "events": "events.jsonl",
                    "journal": "journal.jsonl",
                    "replay_frames": self.replay_frames_dir.name,
                    "annotated_frames": self.annotated_frames_dir.name,
                },
                "summary": self._summary(),
                "finished_at": None,
            }
            self._atomic_write_json(self.session_path, manifest)
            self._thread = threading.Thread(
                target=self._worker,
                name="phoenix-diagnostics-recorder",
                daemon=True,
            )
            self._thread.start()
            return self

    def close(
        self,
        *,
        stats: Mapping[str, Any] | None = None,
        extra: Mapping[str, Any] | None = None,
        journal_entries: Iterable[Mapping[str, Any]] | None = None,
    ) -> Path:
        with self._lock:
            thread = self._thread
            if self._closed:
                return self.session_path
            self._closed = True
        if thread is not None and thread.is_alive():
            # Wait for queued tasks, then ask the worker to finish.
            self._queue.join()
            self._queue.put(None)
            thread.join(timeout=5.0)
        if journal_entries is not None:
            self._write_jsonl(self.directory / "journal.jsonl", list(journal_entries))
        with self._lock:
            self._finalized = True
            if self._started_at is not None:
                manifest = self._manifest(stats=stats, extra=extra)
                self._atomic_write_json(self.session_path, manifest)
        return self.session_path

    def _manifest(
        self,
        *,
        stats: Mapping[str, Any] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "kind": "diagnostic_session",
            "tool": "Phoenix Macro",
            "started_at": self._started_iso,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "locale": self._locale,
            "settings": dict(self._settings),
            "artifacts": {
                "detections": self.detections_path.name,
                "events": "events.jsonl",
                "journal": "journal.jsonl",
                "replay_frames": self.replay_frames_dir.name,
                "annotated_frames": self.annotated_frames_dir.name,
            },
            "summary": self._summary(),
            "stats": dict(stats) if stats is not None else None,
            "extra": dict(extra) if extra is not None else None,
        }

    def _summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "frames_recorded": self._frames_recorded,
                "frames_with_detections": self._frames_with_detections,
                "total_detections": self._total_detections,
                "class_counts": dict(sorted(self._class_counts.items())),
                "dropped_records": self._dropped_records,
                "events_recorded": self._events_recorded,
                "saved_source_frames": self.save_source_frames,
                "saved_annotated_frames": self.save_annotated_frames,
            }

    # ------------------------------------------------------------------ recording API
    def record_frame(
        self,
        *,
        frame_index: int,
        frame: Frame,
        observations: Sequence[Any] = (),
        proposed: Any = None,
        timestamp: float | None = None,
        metrics: Any = None,
        save_source: bool | None = None,
        save_annotated: bool | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Queue one frame record.  Returns immediately; never blocks the caller."""
        if frame is None:
            return None
        obs_list = list(observations)
        entry: dict[str, Any] = {
            "type": "frame",
            "frame_index": int(frame_index),
            "timestamp": float(timestamp if timestamp is not None else (frame.timestamp or 0.0)),
            "wall_time": time.time(),
            "resolution": [int(frame.width), int(frame.height)],
            "objects": [_as_dict(item) for item in obs_list],
            "detected_count": len(obs_list),
            "proposed": _as_dict(proposed) if proposed is not None else None,
            "metrics": _as_dict(metrics) if metrics is not None else None,
            "source_frame": None,
            "annotated_frame": None,
        }
        if extra:
            entry["extra"] = dict(extra)
        save_src = self.save_source_frames if save_source is None else bool(save_source)
        save_ann = self.save_annotated_frames if save_annotated is None else bool(save_annotated)
        image_copy: np.ndarray | None = None
        if save_src or save_ann:
            image_copy = frame.image.copy()
        with self._lock:
            if self._closed:
                return None
            if self.max_frames is not None and int(frame_index) > self.max_frames:
                return None
            self._put_task_locked(("frame", entry, image_copy, obs_list, proposed, save_src, save_ann))
        return entry

    def record_event(self, event: Any) -> None:
        """Queue one structured engine/journal event for ``events.jsonl``."""
        if isinstance(event, Mapping):
            entry = dict(event)
        elif hasattr(event, "to_dict"):
            entry = event.to_dict()
            if hasattr(event, "timestamp"):
                entry.setdefault("timestamp", getattr(event, "timestamp"))
        else:
            entry = {"message": str(event)}
        entry.setdefault("wall_time", time.time())
        with self._lock:
            if self._closed:
                return
            self._put_task_locked(("event", entry))

    def _put_task_locked(self, task: tuple) -> None:
        try:
            self._queue.put_nowait(task)
        except queue.Full:
            self._dropped_records += 1

    # ------------------------------------------------------------------ worker
    def _worker(self) -> None:
        while True:
            task = self._queue.get()
            try:
                if task is None:
                    return
                kind = task[0]
                try:
                    if kind == "frame":
                        self._write_frame_task(task)
                    elif kind == "event":
                        self._append_jsonl(self.directory / "events.jsonl", task[1])
                        with self._lock:
                            self._events_recorded += 1
                except Exception:
                    logger.exception("diagnostic recorder task failed")
                    with self._lock:
                        self._dropped_records += 1
            finally:
                self._queue.task_done()

    def _write_frame_task(self, task: tuple) -> None:
        _, entry, image, observations, proposed, save_src, save_ann = task
        index = int(entry["frame_index"])
        if save_src and image is not None:
            target = self.replay_frames_dir / f"frame_{index:06d}.png"
            try:
                self.replay_frames_dir.mkdir(parents=True, exist_ok=True)
                if imwrite(target, image):
                    entry["source_frame"] = str(target.relative_to(self.directory)).replace("\\", "/")
            except Exception:
                logger.exception("cannot save source diagnostic frame")
        if save_ann and image is not None:
            target = self.annotated_frames_dir / f"frame_{index:06d}.png"
            try:
                self.annotated_frames_dir.mkdir(parents=True, exist_ok=True)
                annotated = annotate_frame(image, observations, proposed)
                if imwrite(target, annotated):
                    entry["annotated_frame"] = str(target.relative_to(self.directory)).replace("\\", "/")
            except Exception:
                logger.exception("cannot annotate diagnostic frame")
        self._append_jsonl(self.detections_path, entry)
        with self._lock:
            self._frames_recorded += 1
            if observations:
                self._frames_with_detections += 1
                self._total_detections += len(observations)
                for item in observations:
                    token_type = getattr(item, "token_type", None)
                    if token_type is None and isinstance(item, Mapping):
                        token_type = item.get("token_type")
                    if token_type:
                        self._class_counts[str(token_type)] += 1

    # ------------------------------------------------------------------ file helpers
    def _append_jsonl(self, path: Path, entry: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False, default=_json_default)
        with self._lock:
            with path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")

    def _write_jsonl(self, path: Path, entries: Sequence[Mapping[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            for entry in entries:
                handle.write(json.dumps(entry, ensure_ascii=False, default=_json_default) + "\n")

    @staticmethod
    def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default), encoding="utf-8")
        tmp.replace(path)


__all__ = ["DiagnosticRecorder", "save_frame_snapshot"]
