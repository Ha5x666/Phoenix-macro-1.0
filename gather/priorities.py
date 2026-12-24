"""Token priority filtering, target scoring and hysteresis-protected switching."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Sequence

from config.models import TokenSetting
from vision.models import Observation


@dataclass(frozen=True)
class Candidate:
    """An eligible observation enriched with user priority and travel cost."""

    observation: Observation
    priority: int
    cost: float

    @property
    def token_type(self) -> str:
        return self.observation.token_type

    @property
    def confidence(self) -> float:
        return self.observation.confidence

    @property
    def center(self) -> tuple[float, float]:
        return self.observation.center

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        return self.observation.bbox

    @property
    def track_id(self) -> int | None:
        return getattr(self.observation, "track_id", None)

    def to_dict(self) -> dict:
        data = self.observation.to_dict()
        data["priority"] = self.priority
        data["cost"] = round(float(self.cost), 2)
        return data


@dataclass(frozen=True)
class TargetSelection:
    target: Candidate | None
    switched: bool = False
    reason: str = "none"
    eligible_count: int = 0


def anchor_cost(anchor_x: float, anchor_y: float) -> Callable[[Observation], float]:
    """Travel-cost estimate used before real navigation metrics exist.

    It is the Euclidean distance in screen pixels from a fixed player anchor
    (normally the frame centre).  This is a documented placeholder for a real
    navigation cost map, not a claim about path distance in game space.
    """

    def cost(observation: Observation) -> float:
        cx, cy = observation.center
        return math.hypot(cx - anchor_x, cy - anchor_y)

    return cost


def target_signature(observation: Observation, cell_size: float = 64.0) -> tuple[str, int, int]:
    """Spatial signature used for bounded retries of a failed token spot."""
    if cell_size <= 0:
        raise ValueError("cell_size must be positive")
    cx, cy = observation.center
    return (
        observation.token_type,
        int(math.floor(cx / cell_size)),
        int(math.floor(cy / cell_size)),
    )


class TargetSelector:
    """Select a target by priority, then navigation cost, with hysteresis.

    Rules (FR-04):
      * disabled token types are ignored;
      * observations below the confidence threshold are ignored;
      * observations older than ``stale_after_ms`` are ignored;
      * highest priority wins, ties are resolved by lowest estimated cost;
      * switching away from an existing valid target requires a priority gain
        of at least ``switch_margin`` and waiting ``min_switch_interval_ms``.
    """

    def __init__(
        self,
        token_settings: Iterable[TokenSetting] | Mapping[str, TokenSetting],
        *,
        confidence_threshold: float = 0.85,
        stale_after_ms: int = 1000,
        switch_margin: int = 5,
        min_switch_interval_ms: int = 800,
        match_radius_px: float = 64.0,
    ) -> None:
        if isinstance(token_settings, Mapping):
            self._settings = dict(token_settings)
        else:
            self._settings = {setting.token_type: setting for setting in token_settings}
        if not 0.0 <= confidence_threshold <= 1.0:
            raise ValueError("confidence_threshold must be within 0..1")
        if stale_after_ms <= 0:
            raise ValueError("stale_after_ms must be positive")
        if switch_margin < 0:
            raise ValueError("switch_margin must be non-negative")
        if min_switch_interval_ms < 0:
            raise ValueError("min_switch_interval_ms must be non-negative")
        if match_radius_px <= 0:
            raise ValueError("match_radius_px must be positive")
        self.confidence_threshold = float(confidence_threshold)
        self.stale_after_s = float(stale_after_ms) / 1000.0
        self.switch_margin = int(switch_margin)
        self.min_switch_interval_s = float(min_switch_interval_ms) / 1000.0
        self.match_radius_px = float(match_radius_px)
        self.base_stale_after_s = float(stale_after_ms) / 1000.0
        self.processing_latency_ms = 0.0
        self.stale_margin_ms = 250.0

    def set_processing_latency_ms(self, latency_ms: float) -> None:
        """Account for real frame processing time without accepting old obs.

        A freshly processed frame may take longer than ``stale_after_ms`` to
        decode/detect; its observations are still fresh for the selection that
        happens immediately after processing.  The effective stale window is
        therefore the larger of the configured threshold and latency + margin.
        Older tracked observations keep their original timestamps and expire.
        """
        self.processing_latency_ms = max(0.0, float(latency_ms))
        self.stale_after_s = max(
            self.base_stale_after_s,
            (self.processing_latency_ms + self.stale_margin_ms) / 1000.0,
        )

    def eligible(
        self,
        observations: Sequence[Observation],
        now: float,
        cost_fn: Callable[[Observation], float],
        exclude_fn: Callable[[Candidate], bool] | None = None,
    ) -> list[Candidate]:
        candidates: list[Candidate] = []
        for observation in observations:
            setting = self._settings.get(observation.token_type)
            if setting is None or not setting.enabled:
                continue
            if observation.confidence + 1e-9 < self.confidence_threshold:
                continue
            age = float(now) - float(observation.observed_at)
            if age > self.stale_after_s + 1e-9:
                continue
            cost = float(cost_fn(observation))
            if not math.isfinite(cost):
                continue
            candidate = Candidate(observation=observation, priority=int(setting.priority), cost=cost)
            if exclude_fn is not None and exclude_fn(candidate):
                continue
            candidates.append(candidate)
        candidates.sort(key=self._rank_key)
        return candidates

    @staticmethod
    def _rank_key(candidate: Candidate) -> tuple:
        cx, cy = candidate.center
        return (
            -candidate.priority,
            candidate.cost,
            -candidate.confidence,
            candidate.token_type,
            round(cx, 3),
            round(cy, 3),
        )

    def _same_target(self, a: Candidate, b: Candidate) -> bool:
        if a.token_type != b.token_type:
            return False
        a_track = getattr(a, "track_id", None)
        b_track = getattr(b, "track_id", None)
        if a_track is not None and b_track is not None:
            return int(a_track) == int(b_track)
        ax, ay = a.center
        bx, by = b.center
        return math.hypot(ax - bx, ay - by) <= self.match_radius_px

    def select(
        self,
        observations: Sequence[Observation],
        now: float,
        cost_fn: Callable[[Observation], float],
        *,
        current: Candidate | None = None,
        last_switch_at: float | None = None,
        exclude_fn: Callable[[Candidate], bool] | None = None,
    ) -> TargetSelection:
        candidates = self.eligible(observations, now, cost_fn, exclude_fn)
        if not candidates:
            return TargetSelection(target=None, switched=False, reason="none", eligible_count=0)

        top = candidates[0]
        if current is None:
            return TargetSelection(target=top, switched=False, reason="initial", eligible_count=len(candidates))

        current_matches = [
            candidate
            for candidate in candidates
            if self._same_target(candidate, current)
        ]
        if not current_matches:
            return TargetSelection(
                target=top,
                switched=True,
                reason="current_lost",
                eligible_count=len(candidates),
            )
        # Prefer the highest-ranked refreshed observation of the current target.
        refreshed_current = current_matches[0]

        if self._same_target(top, refreshed_current):
            return TargetSelection(
                target=top,
                switched=False,
                reason="kept",
                eligible_count=len(candidates),
            )

        priority_gain = top.priority - refreshed_current.priority
        margin_ok = priority_gain >= self.switch_margin
        cooldown_ok = (
            last_switch_at is None
            or (float(now) - float(last_switch_at)) + 1e-9 >= self.min_switch_interval_s
        )
        if margin_ok and cooldown_ok:
            reason = "higher_priority" if priority_gain > 0 else "closer_same_priority"
            return TargetSelection(
                target=top,
                switched=True,
                reason=reason,
                eligible_count=len(candidates),
            )

        reason = "switch_cooldown" if margin_ok and not cooldown_ok else "switch_margin"
        return TargetSelection(
            target=refreshed_current,
            switched=False,
            reason=reason,
            eligible_count=len(candidates),
        )


__all__ = [
    "Candidate",
    "TargetSelection",
    "TargetSelector",
    "anchor_cost",
    "target_signature",
]
