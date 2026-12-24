from __future__ import annotations

import math

import pytest

from config.models import TokenSetting

from gather import (
    Candidate,
    TargetSelector,
    anchor_cost,
    target_signature,
)
from tests.helpers import make_observation


def _settings() -> list[TokenSetting]:
    return [
        TokenSetting("focus", True, 30),
        TokenSetting("red_bomb", True, 80),
        TokenSetting("blue_bomb", False, 100),
    ]


def _selector(**overrides) -> TargetSelector:
    config = dict(
        token_settings=_settings(),
        confidence_threshold=0.9,
        stale_after_ms=1000,
        switch_margin=5,
        min_switch_interval_ms=500,
        match_radius_px=60.0,
    )
    config.update(overrides)
    return TargetSelector(**config)


def test_higher_priority_wins_over_closer_target() -> None:
    selector = _selector()
    near_low = make_observation("focus", 300, 180, observed_at=10.0)
    far_high = make_observation("red_bomb", 600, 180, observed_at=10.0)
    result = selector.select([near_low, far_high], 10.0, anchor_cost(320, 180))
    assert result.target is not None
    assert result.target.token_type == "red_bomb"
    assert result.target.priority == 80
    assert result.reason == "initial"
    assert not result.switched
    assert result.eligible_count == 2


def test_disabled_type_is_ignored_even_with_highest_priority() -> None:
    selector = _selector()
    disabled_high = make_observation("blue_bomb", 320, 180, observed_at=1.0)
    enabled = make_observation("focus", 500, 250, observed_at=1.0)
    result = selector.select([disabled_high, enabled], 1.0, anchor_cost(320, 180))
    assert result.target is not None
    assert result.target.token_type == "focus"
    all_disabled = selector.select([disabled_high], 1.0, anchor_cost(320, 180))
    assert all_disabled.target is None and all_disabled.reason == "none"


def test_tie_priority_chooses_closest_by_navigation_cost() -> None:
    selector = _selector(token_settings=[TokenSetting("focus", True, 50), TokenSetting("red_bomb", True, 50)])
    far = make_observation("red_bomb", 100, 50, observed_at=2.0)
    near = make_observation("focus", 350, 180, observed_at=2.0)
    result = selector.select([far, near], 2.0, anchor_cost(320, 180))
    assert result.target is not None and result.target.token_type == "focus"
    # Reversing list order must not change the deterministic outcome.
    result_reversed = selector.select([near, far], 2.0, anchor_cost(320, 180))
    assert result_reversed.target is not None and result_reversed.target.token_type == "focus"


def test_tie_priority_and_cost_prefers_higher_confidence() -> None:
    selector = _selector(token_settings=[TokenSetting("focus", True, 50), TokenSetting("red_bomb", True, 50)])
    first = make_observation("focus", 320, 180, confidence=0.92, observed_at=3.0)
    second = make_observation("red_bomb", 320, 180, confidence=0.97, observed_at=3.0)
    result = selector.select([first, second], 3.0, anchor_cost(320, 180))
    assert result.target is not None and result.target.token_type == "red_bomb"


def test_low_confidence_and_stale_observations_are_excluded() -> None:
    selector = _selector()
    low_conf = make_observation("red_bomb", 320, 180, confidence=0.899, observed_at=10.0)
    stale = make_observation("red_bomb", 320, 180, confidence=0.99, observed_at=8.9)
    fresh = make_observation("focus", 400, 200, confidence=0.90, observed_at=9.5)
    result = selector.select([low_conf, stale, fresh], 10.0, anchor_cost(320, 180))
    assert result.target is not None and result.target.token_type == "focus"
    assert result.eligible_count == 1
    # Exactly at stale_after_ms boundary is still fresh.
    boundary = make_observation("red_bomb", 320, 180, confidence=0.95, observed_at=9.0)
    result2 = selector.select([boundary], 10.0, anchor_cost(320, 180))
    assert result2.target is not None and result2.target.token_type == "red_bomb"


def test_unknown_token_type_is_ignored() -> None:
    selector = _selector()
    unknown = make_observation("mystery", 320, 180, observed_at=1.0)
    result = selector.select([unknown], 1.0, anchor_cost(320, 180))
    assert result.target is None


def test_custom_cost_function_controls_tie_break() -> None:
    selector = _selector(token_settings=[TokenSetting("focus", True, 50), TokenSetting("red_bomb", True, 50)])
    a = make_observation("focus", 100, 100, observed_at=1.0)
    b = make_observation("red_bomb", 500, 100, observed_at=1.0)
    costs = {"focus": 200.0, "red_bomb": 10.0}
    result = selector.select([a, b], 1.0, lambda obs: costs[obs.token_type])
    assert result.target is not None and result.target.token_type == "red_bomb"


def test_switch_requires_priority_margin() -> None:
    # Gain is 4 (34 vs 30) -> below margin 5, target must be kept.
    selector = _selector(
        switch_margin=5,
        token_settings=[TokenSetting("focus", True, 30), TokenSetting("red_bomb", True, 34)],
    )
    current = make_observation("focus", 320, 180, observed_at=10.0)
    gain4 = make_observation("red_bomb", 100, 100, observed_at=10.0)
    first = selector.select([current], 10.0, anchor_cost(320, 180))
    kept = selector.select([current, gain4], 10.5, anchor_cost(320, 180), current=first.target, last_switch_at=10.0)
    assert kept.target is not None and kept.target.token_type == "focus"
    assert not kept.switched and kept.reason == "switch_margin"
    # Gain equals margin (35 - 30 = 5) -> switch is allowed once margin is met.
    selector2 = _selector(
        switch_margin=5,
        token_settings=[TokenSetting("focus", True, 30), TokenSetting("red_bomb", True, 35)],
    )
    switched = selector2.select([current, gain4], 10.5, anchor_cost(320, 180), current=first.target, last_switch_at=10.0)
    assert switched.target is not None and switched.target.token_type == "red_bomb"
    assert switched.switched and switched.reason == "higher_priority"


def test_switch_respects_cooldown_then_succeeds() -> None:
    selector = _selector(switch_margin=5, min_switch_interval_ms=500)
    current = make_observation("focus", 320, 180, observed_at=10.0)
    candidate = make_observation("red_bomb", 100, 100, observed_at=10.0)
    first = selector.select([current], 10.0, anchor_cost(320, 180))
    during = selector.select([current, candidate], 10.4, anchor_cost(320, 180), current=first.target, last_switch_at=10.0)
    assert during.target is not None and during.target.token_type == "focus"
    assert not during.switched and during.reason == "switch_cooldown"
    after = selector.select([current, candidate], 10.5, anchor_cost(320, 180), current=first.target, last_switch_at=10.0)
    assert after.target is not None and after.target.token_type == "red_bomb"
    assert after.switched and after.reason == "higher_priority"


def test_current_target_is_lost_and_replaced_immediately() -> None:
    selector = _selector(switch_margin=50, min_switch_interval_ms=5000)
    current = make_observation("focus", 320, 180, observed_at=10.0)
    candidate = make_observation("red_bomb", 100, 100, observed_at=10.0)
    first = selector.select([current], 10.0, anchor_cost(320, 180))
    replaced = selector.select([candidate], 10.1, anchor_cost(320, 180), current=first.target, last_switch_at=10.0)
    assert replaced.target is not None and replaced.target.token_type == "red_bomb"
    assert replaced.switched and replaced.reason == "current_lost"


def test_refreshed_current_observation_is_returned_without_switch() -> None:
    selector = _selector()
    old = make_observation("focus", 320, 180, confidence=0.91, observed_at=1.0)
    refreshed = make_observation("focus", 330, 186, confidence=0.96, observed_at=2.0)
    first = selector.select([old], 1.0, anchor_cost(320, 180))
    result = selector.select([refreshed], 2.0, anchor_cost(320, 180), current=first.target, last_switch_at=1.0)
    assert result.target is not None
    assert result.target.center == (330.0, 186.0)
    assert result.target.confidence == 0.96
    assert not result.switched and result.reason == "kept"


def test_equal_priority_switch_to_closer_only_with_zero_margin_and_cooldown() -> None:
    selector = _selector(
        token_settings=[TokenSetting("focus", True, 50), TokenSetting("red_bomb", True, 50)],
        switch_margin=0,
        min_switch_interval_ms=100,
    )
    current = make_observation("focus", 600, 180, observed_at=5.0)
    closer = make_observation("red_bomb", 320, 180, observed_at=5.0)
    first = selector.select([current], 5.0, anchor_cost(320, 180))
    early = selector.select([current, closer], 5.05, anchor_cost(320, 180), current=first.target, last_switch_at=5.0)
    assert early.target is not None and early.target.token_type == "focus" and early.reason == "switch_cooldown"
    later = selector.select([current, closer], 5.1, anchor_cost(320, 180), current=first.target, last_switch_at=5.0)
    assert later.target is not None and later.target.token_type == "red_bomb"
    assert later.switched and later.reason == "closer_same_priority"


def test_exclude_callback_filters_candidates() -> None:
    selector = _selector()
    a = make_observation("red_bomb", 320, 180, observed_at=1.0)
    b = make_observation("focus", 340, 180, observed_at=1.0)
    result = selector.select(
        [a, b],
        1.0,
        anchor_cost(320, 180),
        exclude_fn=lambda candidate: candidate.token_type == "red_bomb",
    )
    assert result.target is not None and result.target.token_type == "focus"


def test_anchor_cost_and_signature_helpers() -> None:
    cost = anchor_cost(100, 100)
    assert cost(make_observation("focus", 130, 140)) == pytest.approx(50.0)
    obs = make_observation("focus", 130, 70)
    assert target_signature(obs, 64.0) == ("focus", 2, 1)
    with pytest.raises(ValueError):
        target_signature(obs, 0)
    with pytest.raises(ValueError):
        _selector(confidence_threshold=1.2)
    with pytest.raises(ValueError):
        _selector(stale_after_ms=0)
    with pytest.raises(ValueError):
        _selector(switch_margin=-1)
    with pytest.raises(ValueError):
        _selector(min_switch_interval_ms=-1)
    with pytest.raises(ValueError):
        _selector(match_radius_px=0)


def test_candidate_serialization_contains_priority_and_cost() -> None:
    candidate = Candidate(make_observation("focus", 320, 180), 77, 12.5)
    data = candidate.to_dict()
    assert data["priority"] == 77 and data["cost"] == 12.5 and data["token_type"] == "focus"
    assert candidate.center == (320.0, 180.0)
    assert math.isclose(candidate.cost, 12.5)
