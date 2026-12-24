"""Game-window capture sources: MSS, recorded frames, deterministic sequences."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence, runtime_checkable

import cv2
import numpy as np

from vision.image_io import imread

from .errors import CaptureUnavailableError, WaitingForWindow
from .models import Frame


@runtime_checkable
class CaptureSource(Protocol):
    """Abstract frame source used by the engine."""

    def is_available(self) -> bool: ...

    def grab(self) -> Frame: ...

    def close(self) -> None: ...


def normalize_region(region: Any) -> dict[str, int] | None:
    """Normalise ``left,top,width,height`` from dict or 4-item sequence."""
    if region is None:
        return None
    if isinstance(region, dict):
        try:
            left = int(region["left"])
            top = int(region["top"])
            width = int(region["width"])
            height = int(region["height"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("region dict must contain integer left, top, width, height") from exc
    else:
        try:
            left, top, width, height = (int(value) for value in region)
        except (TypeError, ValueError) as exc:
            raise ValueError("region must be (left, top, width, height)") from exc
    if width <= 0 or height <= 0:
        raise ValueError("capture region width and height must be positive")
    return {"left": left, "top": top, "width": width, "height": height}


class MSSScreenCapture:
    """Capture a monitor or an explicit screen rectangle through MSS.

    On macOS the process needs Screen Recording permission; on Wayland the
    compositor may deny capture.  All failures are converted to
    :class:`CaptureUnavailableError` so the engine performs a safe stop.
    """

    def __init__(self, region: Any = None, monitor: int = 1, *, window=None) -> None:
        self.region = normalize_region(region)
        self.monitor = int(monitor)
        self.window = window
        self.waiting_for_focus = False
        self.last_error = ""
        self._owner = None
        self._sct: Any = None
        self._lock = threading.RLock()

    def _ensure(self) -> Any:
        if self._sct is not None and self._owner not in (None, threading.get_ident()):
            self.close()
        if self._sct is not None:
            return self._sct
        try:
            import mss  # imported lazily: optional at unit-test time
        except Exception as exc:  # pragma: no cover - dependency is installed
            raise CaptureUnavailableError(f"MSS is not available: {exc}") from exc
        try:
            self._sct = mss.mss()
            self._owner = threading.get_ident()
        except Exception as exc:
            raise CaptureUnavailableError(f"cannot initialise screen capture: {exc}") from exc
        return self._sct

    def is_available(self) -> bool:
        with self._lock:
            try:
                sct = self._ensure()
                if self.window is not None or self.region is not None:
                    return True
                monitors = sct.monitors
                return 0 < self.monitor < len(monitors)
            except Exception as exc:
                self.last_error = str(exc)
                return False

    def grab(self) -> Frame:
        with self._lock:
            try:
                sct = self._ensure()
                if self.window is not None:
                    from .windows import current_window
                    target = current_window(self.window.hwnd, self.window.title)
                    from .windows import foreground_matches
                    self.waiting_for_focus = not foreground_matches(target.hwnd)
                    if self.waiting_for_focus:
                        raise WaitingForWindow(target.title)
                    monitor = normalize_region(target.region)
                elif self.region is not None:
                    monitor = self.region
                else:
                    if not (0 < self.monitor < len(sct.monitors)):
                        raise CaptureUnavailableError(f"monitor {self.monitor} is not available")
                    monitor = sct.monitors[self.monitor]
                shot = sct.grab(monitor)
                raw = np.asarray(shot, dtype=np.uint8)
                if raw.ndim != 3 or raw.shape[2] < 3 or raw.size == 0:
                    raise CaptureUnavailableError("screen capture returned an invalid frame")
                if self.window is not None:
                    if raw.shape[:2] != (target.height, target.width):
                        raise CaptureUnavailableError("Window capture size mismatch")
                    if not foreground_matches(target.hwnd):
                        self.waiting_for_focus = True
                        raise WaitingForWindow(target.title)
                    if current_window(target.hwnd, target.title).region != target.region:
                        raise CaptureUnavailableError("Window moved during capture")
                # MSS raw pixels are BGRA; the first three channels are BGR.
                image = np.ascontiguousarray(raw[:, :, :3])
                return Frame(
                    image=image,
                    timestamp=time.monotonic(),
                    origin=(int(monitor.get("left", 0)), int(monitor.get("top", 0))),
                    source="mss",
                    metadata={"captured_at": time.time(), **(
                        {"window": self.window.title, "hwnd": self.window.hwnd}
                        if self.window else {}
                    )},
                )
            except (CaptureUnavailableError, WaitingForWindow):
                raise
            except Exception as exc:
                raise CaptureUnavailableError(f"screen capture failed: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            sct, self._sct = self._sct, None
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass


def _coerce_frame(item: Frame | np.ndarray, index: int, clock: Callable[[], float]) -> Frame:
    if isinstance(item, Frame):
        return Frame(
            image=item.image.copy(),
            timestamp=clock(),
            origin=item.origin,
            sequence=index,
            source=item.source,
            metadata=dict(item.metadata),
        )
    if isinstance(item, np.ndarray):
        return Frame(image=item.copy(), timestamp=clock(), sequence=index, source="sequence")
    raise TypeError("sequence items must be Frame or numpy arrays")


class SequenceFrameCapture:
    """Deterministic in-memory frame sequence for tests and simulators."""

    def __init__(
        self,
        frames: Sequence[Frame | np.ndarray],
        *,
        loop: bool = True,
        clock: Callable[[], float] | None = None,
        available: bool = True,
    ) -> None:
        if not frames:
            raise ValueError("SequenceFrameCapture requires at least one frame")
        self._frames = list(frames)
        self.loop = loop
        self.clock = clock or time.monotonic
        self._available = available
        self._index = 0
        self._lock = threading.Lock()

    def is_available(self) -> bool:
        return self._available

    def set_available(self, value: bool) -> None:
        self._available = bool(value)

    def reset(self) -> None:
        with self._lock:
            self._index = 0

    def grab(self) -> Frame:
        with self._lock:
            if not self._available:
                raise CaptureUnavailableError("frame source is unavailable")
            if self._index >= len(self._frames):
                if not self.loop:
                    raise CaptureUnavailableError("frame sequence exhausted")
                self._index = 0
            item = self._frames[self._index]
            index = self._index
            self._index += 1
        return _coerce_frame(item, index, self.clock)

    def close(self) -> None:
        pass


class CallableCapture:
    """Adapter turning a frame-provider callable into a :class:`CaptureSource`."""

    def __init__(self, provider: Callable[[], Frame | np.ndarray], *, clock: Callable[[], float] | None = None) -> None:
        self._provider = provider
        self.clock = clock or time.monotonic
        self._available = True
        self._counter = 0

    def set_available(self, value: bool) -> None:
        self._available = bool(value)

    def is_available(self) -> bool:
        return self._available

    def grab(self) -> Frame:
        if not self._available:
            raise CaptureUnavailableError("frame source is unavailable")
        try:
            item = self._provider()
        except CaptureUnavailableError:
            raise
        except Exception as exc:
            raise CaptureUnavailableError(f"frame provider failed: {exc}") from exc
        index = self._counter
        self._counter += 1
        return _coerce_frame(item, index, self.clock)

    def close(self) -> None:
        pass


class RecordedFramesCapture:
    """Replay a directory of recorded PNG/JPEG frames (offline testing)."""

    SUPPORTED_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp"}

    def __init__(
        self,
        directory: Path | str,
        *,
        loop: bool = True,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.directory = Path(directory)
        self.loop = loop
        self.clock = clock or time.monotonic
        self._paths = self._discover()
        self._index = 0
        self._lock = threading.Lock()

    def _discover(self) -> list[Path]:
        if not self.directory.is_dir():
            return []
        return sorted(
            path
            for path in self.directory.iterdir()
            if path.is_file() and path.suffix.lower() in self.SUPPORTED_SUFFIXES
        )

    def is_available(self) -> bool:
        return bool(self._paths)

    def grab(self) -> Frame:
        with self._lock:
            if not self._paths:
                raise CaptureUnavailableError(f"no recorded frames in {self.directory}")
            if self._index >= len(self._paths):
                if not self.loop:
                    raise CaptureUnavailableError("recorded frame sequence exhausted")
                self._index = 0
            path = self._paths[self._index]
            index = self._index
            self._index += 1
        image = imread(path, cv2.IMREAD_COLOR)
        if image is None:
            raise CaptureUnavailableError(f"cannot decode recorded frame: {path}")
        return Frame(image=image, timestamp=self.clock(), sequence=index, source=str(path))

    def close(self) -> None:
        pass


__all__ = [
    "CallableCapture",
    "CaptureSource",
    "MSSScreenCapture",
    "RecordedFramesCapture",
    "SequenceFrameCapture",
    "normalize_region",
]
