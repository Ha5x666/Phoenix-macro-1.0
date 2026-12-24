"""OpenCV template matching with alpha masks, scale search, coarse-to-fine search and NMS."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable, Sequence

import cv2
import numpy as np

from .image_io import imread
from .models import RawMatch, TemplateLoadError


@dataclass(frozen=True)
class ReferenceTemplate:
    label: str
    image_bgr: np.ndarray
    alpha: np.ndarray
    source_path: str = ""

    @property
    def width(self) -> int:
        return int(self.image_bgr.shape[1])

    @property
    def height(self) -> int:
        return int(self.image_bgr.shape[0])


@dataclass(frozen=True)
class _ScaledTemplate:
    label: str
    image_bgr: np.ndarray
    mask: np.ndarray
    gray: np.ndarray
    coarse_gray: np.ndarray
    coarse_mask: np.ndarray
    width: int
    height: int
    coarse_width: int
    coarse_height: int
    scale: float
    coarse_factor: float = 0.4


def load_reference_template(path: Path | str, label: str | None = None) -> ReferenceTemplate:
    """Load an RGBA/RGB template and trim fully transparent borders."""
    source = Path(path)
    raw = imread(source, cv2.IMREAD_UNCHANGED)
    if raw is None:
        raise TemplateLoadError(f"cannot read template image: {source}")
    if raw.ndim == 2:
        raw = cv2.cvtColor(raw, cv2.COLOR_GRAY2BGRA)
    elif raw.shape[2] == 3:
        raw = cv2.cvtColor(raw, cv2.COLOR_BGR2BGRA)
    elif raw.shape[2] == 4:
        pass
    else:
        raise TemplateLoadError(f"unsupported channel count in template: {source}")
    if raw.shape[0] < 4 or raw.shape[1] < 4:
        raise TemplateLoadError(f"template is too small: {source}")
    bgr = raw[:, :, :3].copy()
    alpha = raw[:, :, 3].copy()

    # Trim transparent padding but keep a one-pixel safety margin for resampling.
    visible = alpha > 16
    if not visible.any():
        raise TemplateLoadError(f"template has no visible area: {source}")
    ys, xs = np.where(visible)
    x0 = max(0, int(xs.min()) - 1)
    y0 = max(0, int(ys.min()) - 1)
    x1 = min(bgr.shape[1], int(xs.max()) + 2)
    y1 = min(bgr.shape[0], int(ys.max()) + 2)
    bgr = bgr[y0:y1, x0:x1]
    alpha = alpha[y0:y1, x0:x1]
    if bgr.shape[0] < 4 or bgr.shape[1] < 4:
        raise TemplateLoadError(f"template has no visible area: {source}")
    return ReferenceTemplate(
        label=label or source.stem,
        image_bgr=np.ascontiguousarray(bgr),
        alpha=np.ascontiguousarray(alpha),
        source_path=str(source),
    )


def _resize_template(
    template: ReferenceTemplate,
    scale: float,
    coarse_factor: float,
    *,
    adaptive_coarse: bool = False,
    target_coarse_px: int = 20,
    min_coarse_factor: float = 0.05,
    max_coarse_factor: float = 0.5,
) -> _ScaledTemplate | None:
    width = max(1, int(round(template.width * scale)))
    height = max(1, int(round(template.height * scale)))
    if width < 8 or height < 8:
        return None
    if width == template.width and height == template.height:
        bgr = template.image_bgr
        alpha = template.alpha
    else:
        interpolation = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        bgr = cv2.resize(template.image_bgr, (width, height), interpolation=interpolation)
        alpha = cv2.resize(template.alpha, (width, height), interpolation=interpolation)
    # Anti-aliased edge pixels are unreliable for SQDIFF; keep confident pixels.
    mask = np.where(alpha >= 160, 255, 0).astype(np.uint8)
    if int(mask.sum()) == 0:
        return None
    gray = cv2.cvtColor(np.ascontiguousarray(bgr), cv2.COLOR_BGR2GRAY)

    factor = float(coarse_factor)
    if adaptive_coarse:
        # Normalise the coarse template to a small, roughly constant size so
        # large source templates (up to 657 px) are searched on a very small
        # downscaled frame instead of paying full coarse cost per template.
        longest = max(width, height)
        factor = max(min_coarse_factor, min(max_coarse_factor, float(target_coarse_px) / float(max(1, longest))))
        if factor >= 1.0:
            factor = 0.5
    coarse_w = max(1, int(round(width * factor)))
    coarse_h = max(1, int(round(height * factor)))
    if coarse_w < 4 or coarse_h < 4:
        # Keep at least a 4 px coarse side where possible.
        factor = max(factor, 4.0 / float(max(1, min(width, height))))
        factor = min(0.5, factor)
        coarse_w = max(4, int(round(width * factor)))
        coarse_h = max(4, int(round(height * factor)))
    if coarse_w > width or coarse_h > height:
        coarse_w, coarse_h = width, height
    if coarse_w == width and coarse_h == height:
        coarse_gray = gray
        coarse_mask = mask
    else:
        coarse_gray = cv2.resize(gray, (coarse_w, coarse_h), interpolation=cv2.INTER_AREA)
        coarse_alpha = cv2.resize(alpha, (coarse_w, coarse_h), interpolation=cv2.INTER_AREA)
        coarse_mask = np.where(coarse_alpha >= 150, 255, 0).astype(np.uint8)
        if int(coarse_mask.sum()) == 0:
            return None
    return _ScaledTemplate(
        label=template.label,
        image_bgr=np.ascontiguousarray(bgr),
        mask=np.ascontiguousarray(mask),
        gray=np.ascontiguousarray(gray),
        coarse_gray=np.ascontiguousarray(coarse_gray),
        coarse_mask=np.ascontiguousarray(coarse_mask),
        width=width,
        height=height,
        coarse_width=coarse_w,
        coarse_height=coarse_h,
        scale=scale,
        coarse_factor=factor,
    )


def _bbox_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x0 = max(ax, bx)
    y0 = max(ay, by)
    x1 = min(ax + aw, bx + bw)
    y1 = min(ay + ah, by + bh)
    inter_w = max(0, x1 - x0)
    inter_h = max(0, y1 - y0)
    inter = inter_w * inter_h
    if inter == 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return float(inter) / float(union) if union > 0 else 0.0


def _score_map(result: np.ndarray) -> np.ndarray:
    scores = 1.0 - result
    return np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)


class TemplateMatcher:
    """Find labelled reference templates in BGR frames.

    Two-stage matching keeps CPU usage practical:

      1. **Coarse pass** — frame and templates are downscaled by
         ``coarse_factor`` and compared in grayscale using masked
         ``TM_SQDIFF_NORMED``.  Local maxima above ``coarse_threshold`` become
         candidate locations.
      2. **Refinement** — each candidate is re-matched at full resolution in
         colour inside a small ROI around the candidate; only matches with
         confidence >= ``threshold`` survive, followed by global IoU NMS.

    Setting ``coarse_factor=1.0`` gives an exact full-frame grayscale pass,
    still refined in colour.  True object scores are measured on full-res
    colour templates, so the public confidence scale stays 0..1.
    """

    def __init__(
        self,
        templates: Iterable[ReferenceTemplate],
        *,
        scales: Sequence[float] = (0.75, 1.0),
        threshold: float = 0.85,
        max_per_template: int = 4,
        max_detections: int = 128,
        nms_iou: float = 0.35,
        min_size: int = 8,
        coarse_factor: float = 0.4,
        coarse_threshold_margin: float = 0.10,
        gray_refine_margin: float = 0.05,
        refine_margin_px: int | None = None,
        adaptive_coarse: bool = True,
        target_coarse_px: int = 20,
        min_coarse_factor: float = 0.05,
        max_coarse_factor: float = 0.5,
        ambiguity_margin: float = 0.03,
        competitor_iou: float = 0.25,
    ) -> None:
        if not templates:
            raise TemplateLoadError("at least one template is required")
        if not scales:
            raise ValueError("scales must not be empty")
        if not 0.0 < threshold <= 1.0:
            raise ValueError("threshold must be within (0, 1]")
        if not 0.0 <= float(ambiguity_margin) <= 0.5:
            raise ValueError("ambiguity_margin must be within 0..0.5")
        if not 0.0 <= float(competitor_iou) <= 1.0:
            raise ValueError("competitor_iou must be within 0..1")
        self.ambiguity_margin = float(ambiguity_margin)
        self.competitor_iou = float(competitor_iou)
        if not 0.0 < coarse_factor <= 1.0:
            raise ValueError("coarse_factor must be within (0, 1]")
        if coarse_threshold_margin < 0:
            raise ValueError("coarse_threshold_margin must be non-negative")
        self.threshold = float(threshold)
        self.coarse_factor = float(coarse_factor)
        self.coarse_threshold = max(0.05, self.threshold - float(coarse_threshold_margin))
        self.gray_refine_threshold = max(0.5, self.threshold - float(gray_refine_margin))
        self.max_per_template = int(max_per_template)
        self.max_detections = int(max_detections)
        self.nms_iou = float(nms_iou)
        self.min_size = int(min_size)
        self.refine_margin_px = int(refine_margin_px) if refine_margin_px is not None else 0
        self.adaptive_coarse = bool(adaptive_coarse)
        if int(target_coarse_px) < 4:
            raise ValueError("target_coarse_px must be >= 4")
        self.target_coarse_px = int(target_coarse_px)
        if not 0.0 < min_coarse_factor <= max_coarse_factor <= 1.0:
            raise ValueError("coarse factor bounds must satisfy 0 < min <= max <= 1")
        self.min_coarse_factor = float(min_coarse_factor)
        self.max_coarse_factor = float(max_coarse_factor)
        self.scales = tuple(sorted({float(scale) for scale in scales if scale > 0}))
        if not self.scales:
            raise ValueError("scales must contain positive values")

        scaled: list[_ScaledTemplate] = []
        for template in templates:
            for scale in self.scales:
                item = _resize_template(
                    template,
                    scale,
                    self.coarse_factor,
                    adaptive_coarse=self.adaptive_coarse,
                    target_coarse_px=self.target_coarse_px,
                    min_coarse_factor=self.min_coarse_factor,
                    max_coarse_factor=self.max_coarse_factor,
                )
                if item is not None and min(item.width, item.height) >= self.min_size:
                    scaled.append(item)
        if not scaled:
            raise TemplateLoadError("all templates are too small after scaling")
        self._scaled = tuple(scaled)
        self._lookup: dict[tuple[str, float], _ScaledTemplate] = {}
        for item in self._scaled:
            self._lookup[(item.label, round(float(item.scale), 6))] = item

    @property
    def scaled_count(self) -> int:
        return len(self._scaled)

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(sorted({item.label for item in self._scaled}))

    def _coarse_candidates(
        self,
        template: _ScaledTemplate,
        coarse_gray: np.ndarray,
    ) -> list[tuple[int, int]]:
        coarse_h, coarse_w = coarse_gray.shape[:2]
        if template.coarse_width > coarse_w or template.coarse_height > coarse_h:
            return []
        try:
            result = cv2.matchTemplate(
                coarse_gray,
                template.coarse_gray,
                cv2.TM_SQDIFF_NORMED,
                mask=template.coarse_mask,
            )
        except cv2.error:
            return []
        scores = _score_map(result)
        if float(scores.max(initial=-1.0)) < self.coarse_threshold:
            return []
        kernel_size = max(3, int(round(min(template.coarse_width, template.coarse_height) * 0.30)) | 1)
        local_max = cv2.dilate(scores, np.ones((kernel_size, kernel_size), np.uint8))
        peaks = (scores >= self.coarse_threshold) & (scores >= local_max - 1e-9)
        ys, xs = np.where(peaks)
        if len(xs) == 0:
            return []
        values = scores[ys, xs]
        if len(values) > self.max_per_template:
            top = np.argpartition(values, -self.max_per_template)[-self.max_per_template :]
            xs = xs[top]
            ys = ys[top]
            values = values[top]
        order = np.argsort(values)[::-1]
        return [(int(xs[index]), int(ys[index])) for index in order]

    def _refine_candidate(
        self,
        template: _ScaledTemplate,
        image: np.ndarray,
        full_gray: np.ndarray,
        coarse_x: int,
        coarse_y: int,
    ) -> RawMatch | None:
        frame_h, frame_w = image.shape[:2]
        if template.width > frame_w or template.height > frame_h:
            return None
        factor = float(template.coarse_factor)
        full_x = int(round(coarse_x / factor))
        full_y = int(round(coarse_y / factor))
        margin = self.refine_margin_px if self.refine_margin_px > 0 else max(8, int(round(4.0 / factor)))
        x0 = max(0, full_x - margin)
        y0 = max(0, full_y - margin)
        x1 = min(frame_w, full_x + template.width + margin)
        y1 = min(frame_h, full_y + template.height + margin)
        if x1 - x0 < template.width or y1 - y0 < template.height:
            return None
        # Cheap grayscale full-resolution check rejects almost all coarse false peaks.
        try:
            gray_roi = full_gray[y0:y1, x0:x1]
            gray_result = cv2.matchTemplate(
                gray_roi,
                template.gray,
                cv2.TM_SQDIFF_NORMED,
                mask=template.mask,
            )
        except cv2.error:
            return None
        gray_scores = _score_map(gray_result)
        _, gray_max, _, _ = cv2.minMaxLoc(gray_scores)
        if float(gray_max) + 1e-9 < self.gray_refine_threshold:
            return None
        roi = image[y0:y1, x0:x1]
        try:
            result = cv2.matchTemplate(
                roi,
                template.image_bgr,
                cv2.TM_SQDIFF_NORMED,
                mask=template.mask,
            )
        except cv2.error:
            return None
        scores = _score_map(result)
        _, max_value, _, max_location = cv2.minMaxLoc(scores)
        confidence = float(min(1.0, max(0.0, max_value)))
        if confidence + 1e-9 < self.threshold:
            return None
        loc_x, loc_y = max_location
        return RawMatch(
            label=template.label,
            bbox=(x0 + int(loc_x), y0 + int(loc_y), template.width, template.height),
            confidence=confidence,
            scale=float(template.scale),
        )

    def match_tracked(
        self,
        image_bgr: np.ndarray,
        *,
        label: str,
        scale: float,
        bbox: tuple[int, int, int, int],
        search_margin_px: int = 48,
        threshold: float | None = None,
    ) -> RawMatch | None:
        """Re-match one known template around its previous bbox (small ROI)."""
        if not isinstance(image_bgr, np.ndarray) or image_bgr.ndim != 3 or image_bgr.shape[2] != 3:
            raise ValueError("image_bgr must have shape (H, W, 3)")
        if image_bgr.dtype != np.uint8:
            raise ValueError("image_bgr must have dtype uint8")
        key = (str(label), round(float(scale), 6))
        template = self._lookup.get(key)
        if template is None:
            # Fall back to nearest configured scale for this label.
            candidates = [item for item in self._scaled if item.label == label]
            if not candidates:
                return None
            template = min(candidates, key=lambda item: abs(item.scale - float(scale)))
        image = np.ascontiguousarray(image_bgr)
        frame_h, frame_w = image.shape[:2]
        if template.width > frame_w or template.height > frame_h:
            return None
        x, y, width, height = (int(value) for value in bbox)
        margin = max(0, int(search_margin_px))
        x0 = max(0, x - margin)
        y0 = max(0, y - margin)
        x1 = min(frame_w, x + width + margin)
        y1 = min(frame_h, y + height + margin)
        if x1 - x0 < template.width or y1 - y0 < template.height:
            return None
        roi = image[y0:y1, x0:x1]
        try:
            result = cv2.matchTemplate(roi, template.image_bgr, cv2.TM_SQDIFF_NORMED, mask=template.mask)
        except cv2.error:
            return None
        scores = _score_map(result)
        _, max_value, _, max_location = cv2.minMaxLoc(scores)
        need = float(self.threshold) if threshold is None else float(threshold)
        if float(max_value) + 1e-9 < need:
            return None
        loc_x, loc_y = max_location
        return RawMatch(
            label=template.label,
            bbox=(x0 + int(loc_x), y0 + int(loc_y), template.width, template.height),
            confidence=float(min(1.0, max(0.0, max_value))),
            scale=float(template.scale),
        )

    def match(self, image_bgr: np.ndarray) -> list[RawMatch]:
        if not isinstance(image_bgr, np.ndarray) or image_bgr.ndim != 3 or image_bgr.shape[2] != 3:
            raise ValueError("image_bgr must have shape (H, W, 3)")
        if image_bgr.dtype != np.uint8:
            raise ValueError("image_bgr must have dtype uint8")
        image = np.ascontiguousarray(image_bgr)
        frame_h, frame_w = image.shape[:2]
        full_gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        coarse_cache: dict[float, np.ndarray] = {}

        def coarse_for(factor: float) -> np.ndarray:
            key = round(float(factor), 6)
            cached = coarse_cache.get(key)
            if cached is not None:
                return cached
            if key >= 1.0:
                resized = full_gray
            else:
                resized = cv2.resize(
                    full_gray,
                    (
                        max(1, int(round(frame_w * key))),
                        max(1, int(round(frame_h * key))),
                    ),
                    interpolation=cv2.INTER_AREA,
                )
            coarse_cache[key] = resized
            return resized

        raw: list[RawMatch] = []
        for template in self._scaled:
            if template.width > frame_w or template.height > frame_h:
                continue
            coarse_gray = coarse_for(template.coarse_factor)
            candidates = self._coarse_candidates(template, coarse_gray)
            for coarse_x, coarse_y in candidates:
                refined = self._refine_candidate(template, image, full_gray, coarse_x, coarse_y)
                if refined is not None:
                    raw.append(refined)

        # Cross-class competition for the same image region: a high SQDIFF
        # score alone is not trusted when a different template fits almost as
        # well.  Mark such matches ambiguous instead of showing a guessed name.
        if raw and self.ambiguity_margin > 0.0:
            evaluated: list[RawMatch] = []
            for candidate in raw:
                cx, cy, cw, ch = candidate.bbox
                ccx, ccy = cx + cw / 2.0, cy + ch / 2.0
                best_other: RawMatch | None = None
                for other in raw:
                    if other is candidate or other.label == candidate.label:
                        continue
                    ox, oy, ow, oh = other.bbox
                    ocx, ocy = ox + ow / 2.0, oy + oh / 2.0
                    iou = _bbox_iou(candidate.bbox, other.bbox)
                    close = math.hypot(ccx - ocx, ccy - ocy) <= 0.35 * max(cw, ch, ow, oh)
                    if iou >= self.competitor_iou or close:
                        if best_other is None or other.confidence > best_other.confidence:
                            best_other = other
                if best_other is not None:
                    margin = candidate.confidence - best_other.confidence
                    if margin + 1e-9 < self.ambiguity_margin:
                        candidate = replace(
                            candidate,
                            runner_up=best_other.label,
                            runner_up_confidence=best_other.confidence,
                            margin=margin,
                            ambiguous=True,
                            status="ambiguous",
                        )
                    else:
                        candidate = replace(
                            candidate,
                            runner_up=best_other.label,
                            runner_up_confidence=best_other.confidence,
                            margin=margin,
                            status="candidate",
                        )
                evaluated.append(candidate)
            raw = evaluated

        raw.sort(key=lambda item: item.confidence, reverse=True)
        kept: list[RawMatch] = []
        for candidate in raw:
            duplicate = False
            for existing in kept:
                if _bbox_iou(candidate.bbox, existing.bbox) > self.nms_iou:
                    duplicate = True
                    break
            if not duplicate:
                kept.append(candidate)
                if len(kept) >= self.max_detections:
                    break
        return kept


__all__ = [
    "ReferenceTemplate",
    "TemplateMatcher",
    "_bbox_iou",
    "load_reference_template",
]
