"""Deterministic synthetic game world for demos and end-to-end tests.

It renders real PNG templates from ``assets/`` onto a generated background,
reacts to simulated mouse clicks by removing a token and updating a HUD bar,
and thus lets the full engine loop run without touching the real game or OS.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

import cv2
import numpy as np

from capture.models import Frame
from config.catalog import Catalog
from controller.simulated import ControlAction
from vision.image_io import imread

_DEMO_CANDIDATES = (
    "blue_bomb",
    "red_bomb",
    "focus",
    "white_boost",
    "pollen_mark",
    "rage",
    "triangulate",
    "fetch",
)

# Alternating dark/medium tones keep the synthetic HUD clearly observable by the
# verifier (grayscale delta > 35) without bright saturated blocks that would
# create excessive coarse false peaks in the 50-template detector.
_HUD_COLORS = (
    (70, 45, 25),
    (40, 125, 55),
    (85, 55, 35),
    (35, 115, 80),
    (90, 60, 40),
    (45, 120, 75),
)


@dataclass
class _WorldToken:
    token_type: str
    x: int
    y: int
    width: int
    height: int
    image_bgr: np.ndarray
    alpha: np.ndarray

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2.0, self.y + self.height / 2.0)

    def contains(self, x: float, y: float, padding: float = 16.0) -> bool:
        return (
            self.x - padding <= x <= self.x + self.width + padding
            and self.y - padding <= y <= self.y + self.height + padding
        )


class SyntheticWorld:
    def __init__(
        self,
        catalog: Catalog,
        *,
        width: int = 640,
        height: int = 360,
        token_scale: float = 0.75,
        max_tokens: int = 4,
        clock: Callable[[], float] | None = None,
        seed: int = 7,
    ) -> None:
        self.catalog = catalog
        self.width = int(width)
        self.height = int(height)
        self.token_scale = float(token_scale)
        self.clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._sequence = 0
        self._score = 0
        self._rng = np.random.default_rng(seed)
        self._background = self._build_background()

        chosen = [token_id for token_id in _DEMO_CANDIDATES if token_id in catalog.tokens][:max_tokens]
        if not chosen:
            chosen = list(catalog.token_order[:max_tokens])
        self._tokens = self._spawn_tokens(chosen)

    # ------------------------------------------------------------------ setup helpers
    def _build_background(self) -> np.ndarray:
        width, height = self.width, self.height
        base = np.zeros((height, width, 3), dtype=np.float32)
        xs = np.linspace(0.0, 1.0, width, dtype=np.float32)
        ys = np.linspace(0.0, 1.0, height, dtype=np.float32)
        base[:, :, 0] = 70 + 50 * xs[None, :]
        base[:, :, 1] = 95 + 35 * ys[:, None]
        base[:, :, 2] = 40 + 30 * xs[None, :]
        noise = self._rng.normal(0.0, 3.0, size=(height, width, 1)).astype(np.float32)
        base += noise
        image = np.clip(base, 0, 255).astype(np.uint8)
        # Static decorative shapes so the scene resembles a textured field.
        for index in range(18):
            cx = int((index * 97) % width)
            cy = int((index * 53) % height)
            color = (int(55 + index * 4) % 255, int(120 + index * 3) % 255, int(55 + index * 2) % 255)
            cv2.circle(image, (cx, cy), 12 + index % 9, color, -1, cv2.LINE_AA)
        cv2.line(image, (0, height - 70), (width, height - 10), (120, 140, 70), 3, cv2.LINE_AA)
        return image

    def _load_token(self, token_type: str) -> tuple[np.ndarray, np.ndarray]:
        path = self.catalog.token_path(token_type)
        raw = imread(path, cv2.IMREAD_UNCHANGED)
        if raw is None or raw.ndim != 3 or raw.shape[2] != 4:
            raise ValueError(f"cannot load token template for simulation: {path}")
        bgr = raw[:, :, :3]
        alpha = raw[:, :, 3]
        target_w = max(8, int(round(bgr.shape[1] * self.token_scale)))
        target_h = max(8, int(round(bgr.shape[0] * self.token_scale)))
        bgr = cv2.resize(bgr, (target_w, target_h), interpolation=cv2.INTER_AREA)
        alpha = cv2.resize(alpha, (target_w, target_h), interpolation=cv2.INTER_AREA)
        return bgr, alpha

    def _spawn_tokens(self, token_ids: list[str]) -> list[_WorldToken]:
        slots = [(60, 90), (390, 95), (240, 235), (470, 220), (50, 235), (300, 50)]
        tokens: list[_WorldToken] = []
        for token_id, (x, y) in zip(token_ids, slots):
            bgr, alpha = self._load_token(token_id)
            height, width = bgr.shape[:2]
            if width >= self.width or height >= self.height:
                continue
            x = min(max(0, x), self.width - width)
            y = min(max(0, y), self.height - height)
            tokens.append(_WorldToken(token_id, x, y, width, height, bgr, alpha))
        return tokens

    # ------------------------------------------------------------------ world logic
    def on_control_action(self, action: ControlAction) -> None:
        if action.kind == "click" and action.x is not None and action.y is not None:
            self.click_at(action.x, action.y)

    def click_at(self, x: float, y: float) -> bool:
        """Remove a token under the click and trigger a visible HUD reaction."""
        with self._lock:
            for index, token in enumerate(self._tokens):
                if token.contains(x, y):
                    del self._tokens[index]
                    self._score += 1
                    return True
            return False

    def frame(self) -> Frame:
        with self._lock:
            image = self._background.copy()
            for token in self._tokens:
                roi = image[token.y : token.y + token.height, token.x : token.x + token.width]
                alpha = token.alpha.astype(np.float32)[..., None] / 255.0
                blended = token.image_bgr.astype(np.float32) * alpha + roi.astype(np.float32) * (1.0 - alpha)
                image[token.y : token.y + token.height, token.x : token.x + token.width] = np.clip(
                    blended, 0, 255
                ).astype(np.uint8)
            color = _HUD_COLORS[self._score % len(_HUD_COLORS)]
            cv2.rectangle(image, (10, 8), (520, 78), color, -1)
            cv2.rectangle(image, (10, 8), (520, 78), (240, 240, 240), 2)
            cv2.putText(
                image,
                f"SCORE {self._score}",
                (24, 58),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.15,
                (250, 250, 250),
                3,
                cv2.LINE_AA,
            )
            index = self._sequence
            self._sequence += 1
        return Frame(
            image=image,
            timestamp=float(self.clock()),
            origin=(0, 0),
            sequence=index,
            source="simulation",
        )

    @property
    def score(self) -> int:
        with self._lock:
            return self._score

    @property
    def remaining_tokens(self) -> int:
        with self._lock:
            return len(self._tokens)

    def snapshot_tokens(self) -> list[dict]:
        with self._lock:
            return [
                {"token_type": token.token_type, "center": token.center, "bbox": (token.x, token.y, token.width, token.height)}
                for token in self._tokens
            ]


__all__ = ["SyntheticWorld"]
