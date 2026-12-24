from __future__ import annotations

import pytest

from engine import ACTIVE_STATES, InvalidTransitionError, SessionState, StateMachine


def test_main_happy_path_state_sequence() -> None:
    sm = StateMachine()
    assert sm.state == SessionState.IDLE
    for target in (
        SessionState.NAVIGATING,
        SessionState.FARMING,
        SessionState.TARGETING,
        SessionState.COLLECTING,
        SessionState.VERIFYING,
        SessionState.FARMING,
        SessionState.TARGETING,
    ):
        sm.transition(target, "test", timestamp=1.5)
    assert [record.to_state for record in sm.history] == [
        SessionState.NAVIGATING,
        SessionState.FARMING,
        SessionState.TARGETING,
        SessionState.COLLECTING,
        SessionState.VERIFYING,
        SessionState.FARMING,
        SessionState.TARGETING,
    ]
    assert [record.sequence for record in sm.history] == list(range(1, 8))
    assert sm.history[0].from_state == SessionState.IDLE
    assert sm.history[0].timestamp == 1.5


def test_invalid_transitions_are_rejected_without_changing_state() -> None:
    sm = StateMachine()
    with pytest.raises(InvalidTransitionError, match="IDLE -> FARMING"):
        sm.transition(SessionState.FARMING)
    assert sm.state == SessionState.IDLE and sm.history == []
    with pytest.raises(InvalidTransitionError, match="unknown state"):
        sm.transition("NAVIGATING")  # type: ignore[arg-type]
    sm.transition(SessionState.NAVIGATING)
    with pytest.raises(InvalidTransitionError):
        sm.transition(SessionState.VERIFYING)
    assert sm.state == SessionState.NAVIGATING


@pytest.mark.parametrize("active", sorted(ACTIVE_STATES, key=lambda s: s.value))
def test_every_active_state_supports_pause_recover_and_stop(active: SessionState) -> None:
    # Reach the active state through a valid path when direct IDLE -> state is invalid.
    path = {
        SessionState.NAVIGATING: [SessionState.NAVIGATING],
        SessionState.FARMING: [SessionState.NAVIGATING, SessionState.FARMING],
        SessionState.TARGETING: [SessionState.NAVIGATING, SessionState.FARMING, SessionState.TARGETING],
        SessionState.COLLECTING: [
            SessionState.NAVIGATING,
            SessionState.FARMING,
            SessionState.TARGETING,
            SessionState.COLLECTING,
        ],
        SessionState.VERIFYING: [
            SessionState.NAVIGATING,
            SessionState.FARMING,
            SessionState.TARGETING,
            SessionState.COLLECTING,
            SessionState.VERIFYING,
        ],
    }[active]
    for branch in (SessionState.PAUSED, SessionState.RECOVERING, SessionState.STOPPED):
        sm = StateMachine()
        for step in path:
            sm.transition(step)
        sm.transition(branch)
        assert sm.state == branch
        if branch == SessionState.PAUSED:
            sm.transition(active)
            assert sm.state == active
        if branch == SessionState.RECOVERING:
            with pytest.raises(InvalidTransitionError):
                sm.transition(SessionState.FARMING if active != SessionState.FARMING else SessionState.TARGETING)
            sm.transition(SessionState.STOPPED)
            assert sm.state == SessionState.STOPPED


def test_paused_can_stop_or_recover_and_stopped_can_restart() -> None:
    sm = StateMachine()
    sm.transition(SessionState.NAVIGATING)
    sm.transition(SessionState.PAUSED)
    sm.transition(SessionState.STOPPED)
    assert sm.state == SessionState.STOPPED
    sm.transition(SessionState.NAVIGATING, "new session")
    assert sm.state == SessionState.NAVIGATING

    sm2 = StateMachine()
    sm2.transition(SessionState.NAVIGATING)
    sm2.transition(SessionState.PAUSED)
    sm2.transition(SessionState.RECOVERING)
    assert sm2.state == SessionState.RECOVERING
    sm2.transition(SessionState.STOPPED)
    assert not sm2.can_transition(SessionState.RECOVERING)


def test_force_stop_is_a_total_safety_valve() -> None:
    sm = StateMachine()
    record = sm.force_stop("internal_error", timestamp=2.0)
    assert sm.state == SessionState.STOPPED
    assert record.from_state == SessionState.IDLE and record.to_state == SessionState.STOPPED
    assert record.reason == "internal_error"
