"""Test doubles and image helpers shared by the test-suite."""

from __future__ import annotations

import time
from typing import Callable, Iterable, Sequence

import cv2
import numpy as np

from capture.errors import CaptureUnavailableError
from capture.focus import FocusMonitor
from capture.models import Frame
from capture.sources import CaptureSource
from config.catalog import Catalog
from config.models import FieldDefinition, Profile, Route, RouteStep, TokenSetting, normalize_profile, validate_profile
from controller.simulated import SimulatedController
from vision.image_io import imread, imwrite
from vision.models import Observation


class SimClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now

    def set(self, seconds: float) -> float:
        self.now = float(seconds)
        return self.now


def make_frame(
    *,
    width: int = 640,
    height: int = 360,
    fill: tuple[int, int, int] | int = 20,
    timestamp: float | None = None,
) -> Frame:
    if isinstance(fill, int):
        image = np.full((height, width, 3), fill, dtype=np.uint8)
    else:
        image = np.empty((height, width, 3), dtype=np.uint8)
        image[:, :] = np.array(fill, dtype=np.uint8)
    return Frame(image=image, timestamp=timestamp)


def make_observation(
    token_type: str,
    cx: float,
    cy: float,
    *,
    width: int = 40,
    height: int = 40,
    confidence: float = 0.95,
    observed_at: float = 0.0,
) -> Observation:
    return Observation(
        token_type=token_type,
        bbox=(int(round(cx - width / 2)), int(round(cy - height / 2)), width, height),
        confidence=confidence,
        observed_at=observed_at,
    )


def paste_token(
    image: np.ndarray,
    path,
    x: int,
    y: int,
    *,
    scale: float = 1.0,
) -> tuple[int, int, int, int]:
    """Alpha-blend an RGBA asset onto a BGR image; returns the visible bbox."""
    raw = imread(path, cv2.IMREAD_UNCHANGED)
    assert raw is not None and raw.ndim == 3 and raw.shape[2] == 4
    bgr = raw[:, :, :3]
    alpha = raw[:, :, 3]
    if scale != 1.0:
        width = max(1, int(round(bgr.shape[1] * scale)))
        height = max(1, int(round(bgr.shape[0] * scale)))
        bgr = cv2.resize(bgr, (width, height), interpolation=cv2.INTER_AREA)
        alpha = cv2.resize(alpha, (width, height), interpolation=cv2.INTER_AREA)
    h, w = bgr.shape[:2]
    roi = image[y : y + h, x : x + w].astype(np.float32)
    a = alpha.astype(np.float32)[..., None] / 255.0
    blended = bgr.astype(np.float32) * a + roi * (1.0 - a)
    image[y : y + h, x : x + w] = np.clip(blended, 0, 255).astype(np.uint8)
    return (x, y, w, h)


def write_test_image(path, image: np.ndarray) -> bool:
    """cv2.imwrite replacement that also works with non-ASCII Windows paths."""
    return imwrite(path, image)


def textured_background(width: int = 640, height: int = 360, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = rng.integers(40, 110, size=(height, width, 1), dtype=np.uint8)
    image = np.repeat(base, 3, axis=2).astype(np.uint8)
    for index in range(12):
        cx = (index * 83 + 17) % width
        cy = (index * 59 + 23) % height
        color = (int(60 + index * 9) % 255, int(90 + index * 5) % 255, int(40 + index * 7) % 255)
        cv2.circle(image, (cx, cy), 18, color, -1, cv2.LINE_AA)
    return image


class ScriptedDetector:
    """Detector test double; re-stamps observations with the frame timestamp."""

    def __init__(self, script: Sequence[Sequence[Observation]] | Callable[[Frame, int], Sequence[Observation]], *, restamp: bool = True) -> None:
        self._script = script
        self._restamp = restamp
        self.calls = 0

    def detect(self, frame: Frame) -> list[Observation]:
        index = self.calls
        self.calls += 1
        if callable(self._script):
            items = list(self._script(frame, index))
        else:
            items = list(self._script[min(index, len(self._script) - 1)])
        if not self._restamp:
            return items
        timestamp = float(frame.timestamp) if frame.timestamp is not None else time.monotonic()
        return [
            Observation(
                item.token_type,
                item.bbox,
                item.confidence,
                timestamp,
                scale=getattr(item, "scale", 1.0),
                track_id=getattr(item, "track_id", None),
            )
            for item in items
        ]


class LandmarkScript:
    def __init__(self, landmarks_for: Callable[[Frame], Iterable[str]] | Iterable[str]) -> None:
        self._source = landmarks_for
        self.calls = 0

    def detect(self, frame: Frame):
        from vision.models import LandmarkMatch

        if callable(self._source):
            names = list(self._source(frame))
        else:
            names = list(self._source)
        self.calls += 1
        return [LandmarkMatch(name, (0, 0, 10, 10), 0.99) for name in names]


class MutableFocusMonitor(FocusMonitor):
    def __init__(self, focused: bool = True) -> None:
        self.focused = focused
        self.raise_error = False

    def has_focus(self) -> bool:
        if self.raise_error:
            raise RuntimeError("focus backend broken")
        return self.focused

    def describe(self) -> str:
        return "mutable-test-focus"


class ScriptedCapture(CaptureSource):
    """Capture source driven by a callable or static image sequence."""

    def __init__(
        self,
        provider: Callable[[], Frame | np.ndarray] | Sequence[Frame | np.ndarray],
        *,
        clock: Callable[[], float] | None = None,
        available: bool = True,
    ) -> None:
        self._provider = provider
        self.clock = clock or time.monotonic
        self.available = available
        self.grabs = 0
        self._index = 0

    def is_available(self) -> bool:
        return self.available

    def grab(self) -> Frame:
        if not self.available:
            raise CaptureUnavailableError("scripted capture unavailable")
        self.grabs += 1
        if callable(self._provider):
            item = self._provider()
        else:
            seq = self._provider
            item = seq[min(self._index, len(seq) - 1)]
            self._index += 1
        if isinstance(item, Frame):
            return item
        if isinstance(item, np.ndarray):
            return Frame(image=item, timestamp=self.clock(), source="scripted")
        raise TypeError("ScriptedCapture provider must return Frame or ndarray")

    def close(self) -> None:
        pass


def catalog_with_fields(
    base: Catalog,
    fields: Sequence[FieldDefinition],
    token_ids: Sequence[str] | None = None,
) -> Catalog:
    ids = list(token_ids) if token_ids is not None else ["focus", "red_bomb", "blue_bomb", "pollen_mark"]
    tokens = {token_id: base.tokens[token_id] for token_id in ids}
    return Catalog(
        asset_dir=base.asset_dir,
        fields={field.id: field for field in fields},
        tokens=tokens,
        field_order=tuple(field.id for field in fields),
        token_order=tuple(ids),
    )


def simple_field(
    field_id: str = "test_field",
    routes: Sequence[Route] | None = None,
) -> FieldDefinition:
    if routes is None:
        routes = (
            Route(
                id="test_walk",
                method="walk",
                steps=(RouteStep("tap", "w"),),
                arrival_timeout_ms=2000,
            ),
        )
    return FieldDefinition(id=field_id, name="Test Field", routes=tuple(routes))


def profile_for(
    catalog: Catalog,
    *,
    field_id: str = "test_field",
    cannon: bool = False,
    priorities: dict[str, tuple[bool, int]] | None = None,
    **overrides,
) -> Profile:
    profile = catalog.default_profile(field_id=field_id, cannon_enabled=cannon)
    if priorities:
        for setting in profile.tokens:
            if setting.token_type in priorities:
                setting.enabled, setting.priority = priorities[setting.token_type]
    for key, value in overrides.items():
        setattr(profile, key, value)
    return validate_profile(normalize_profile(profile, catalog), catalog)
