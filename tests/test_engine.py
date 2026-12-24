from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
import pytest

from capture import CallableCapture, CaptureUnavailableError, Frame
from config import Catalog, ConfigError, FieldDefinition, Profile, Route, RouteStep
from controller import SimulatedController
from engine import Engine, EventKind, InvalidTransitionError, SessionState
from telemetry import EventJournal
from tests.helpers import (
    LandmarkScript,
    MutableFocusMonitor,
    ScriptedCapture,
    ScriptedDetector,
    SimClock,
    catalog_with_fields,
    make_frame,
    make_observation,
    profile_for,
    simple_field,
)

TOKEN_IDS = ["focus", "red_bomb", "blue_bomb", "pollen_mark"]


@dataclass
class Harness:
    clock: SimClock
    catalog: Catalog
    field: FieldDefinition
    profile: Profile
    controller: SimulatedController
    capture: object
    detector: ScriptedDetector
    focus: MutableFocusMonitor
    engine: Engine
    journal: EventJournal

    def start(self, profile: Profile | None = None) -> bool:
        return self.engine.start(profile or self.profile)

    def tick(self, advance: float = 0.0) -> None:
        if advance:
            self.clock.advance(advance)
        self.engine.tick()

    def events(self, kind: str) -> list[dict]:
        return [entry for entry in self.journal.entries if entry["kind"] == kind]

    def states(self) -> list[str]:
        return [entry["data"]["to"] for entry in self.journal.entries if entry["kind"] == EventKind.STATE_CHANGED]


def make_harness(
    catalog: Catalog,
    *,
    field: FieldDefinition | None = None,
    priorities: dict[str, tuple[bool, int]] | None = None,
    detector: ScriptedDetector | None = None,
    landmarks=None,
    focus: MutableFocusMonitor | None = None,
    controller: SimulatedController | None = None,
    capture=None,
    max_step_px: float = 240.0,
    tolerance_px: float = 12.0,
    clock: SimClock | None = None,
    focus_grace_s: float = 0.0,
    **profile_overrides,
) -> Harness:
    clock = clock or SimClock(0.0)
    field = field or simple_field(
        "test_field",
        routes=(Route("test_instant", "walk", steps=(), arrival_timeout_ms=5000),),
    )
    small_catalog = catalog_with_fields(catalog, [field], token_ids=TOKEN_IDS)
    profile = profile_for(small_catalog, field_id=field.id, priorities=priorities, **profile_overrides)
    controller = controller or SimulatedController(initial_cursor=(0.0, 0.0))
    focus = focus or MutableFocusMonitor(True)
    if capture is None:
        capture = ScriptedCapture(
            lambda: make_frame(timestamp=clock()),
            clock=clock,
        )
    if detector is None:
        detector = ScriptedDetector([[]])
    journal = EventJournal(None)
    engine = Engine(
        catalog=small_catalog,
        capture=capture,
        controller=controller,
        detector=detector,
        landmark_detector=landmarks,
        focus_monitor=focus,
        journal=journal,
        clock=clock,
        max_step_px=max_step_px,
        tolerance_px=tolerance_px,
        focus_grace_s=focus_grace_s,
    )
    return Harness(clock, small_catalog, field, profile, controller, capture, detector, focus, engine, journal)


def test_full_farming_cycle_confirms_collection_and_journals_events(catalog: Catalog) -> None:
    controller = SimulatedController(initial_cursor=(320.0, 180.0))
    before = np.full((360, 640, 3), 30, dtype=np.uint8)
    after = before.copy()
    after[:100, :] = 220  # observable change outside the target bbox
    clicked = lambda: any(action.kind == "click" for action in controller.actions)
    provider = lambda: Frame(after.copy() if clicked() else before.copy(), timestamp=0.0)
    observation = make_observation("focus", 320, 180, confidence=0.96)
    detector = ScriptedDetector(lambda frame, index: [] if clicked() else [observation])

    h = make_harness(
        catalog,
        controller=controller,
        capture=ScriptedCapture(provider),
        detector=detector,
        collect_action_ms=100,
        verify_min_scene_change=0.01,
    )
    assert h.start()
    assert h.engine.state == SessionState.NAVIGATING

    h.tick()
    assert h.engine.state == SessionState.FARMING
    h.tick()
    assert h.engine.state == SessionState.TARGETING
    assert h.engine.target is not None and h.engine.target.token_type == "focus"

    h.tick()
    assert h.engine.state == SessionState.COLLECTING
    clicks = [action for action in controller.actions if action.kind == "click"]
    assert len(clicks) == 1 and clicks[0].button == "left"
    assert len(h.events(EventKind.COLLECT_ATTEMPT)) == 1

    # The collect action must be awaited instead of verifying immediately.
    h.tick(0.05)
    assert h.engine.state == SessionState.COLLECTING
    assert h.events(EventKind.COLLECT_UNCONFIRMED) == []

    h.tick(0.05)  # total 100 ms
    assert h.engine.state == SessionState.VERIFYING
    h.tick()  # fresh frame + verifier
    assert h.engine.state == SessionState.FARMING

    assert h.states() == ["NAVIGATING", "FARMING", "TARGETING", "COLLECTING", "VERIFYING", "FARMING"]
    stats = h.engine.stats.snapshot()
    assert stats["navigation_started"] == 1 and stats["navigation_completed"] == 1
    assert stats["targets_selected"] == 1
    assert stats["collect_attempts"] == 1
    assert stats["confirmed_collections"] == 1
    assert stats["unconfirmed_collections"] == 0
    assert stats["errors"] == 0 and stats["recoveries"] == 0
    assert stats["frames_processed"] >= 6
    confirmed = h.events(EventKind.COLLECT_CONFIRMED)
    assert len(confirmed) == 1
    assert confirmed[0]["data"]["verification"]["confirmed"] is True
    assert confirmed[0]["data"]["verification"]["reason"] == "target_disappeared_and_scene_changed"
    assert h.engine.target is None and controller.held_keys == set()
    assert h.events(EventKind.FAULT) == []
    kinds = {entry["kind"] for entry in h.journal.entries}
    assert {
        EventKind.STATE_CHANGED,
        EventKind.ROUTE_SELECTED,
        EventKind.NAVIGATION_STARTED,
        EventKind.NAVIGATION_ARRIVED,
        EventKind.TARGETS_OBSERVED,
        EventKind.TARGET_SELECTED,
        EventKind.COLLECT_ATTEMPT,
        EventKind.COLLECT_CONFIRMED,
    } <= kinds

    # Remaining in FARMING with no tokens is quiet and safe.
    events_before = len(h.journal.entries)
    h.tick(0.1)
    h.tick(0.1)
    assert h.engine.state == SessionState.FARMING
    assert len(h.journal.entries) == events_before


def test_pause_releases_held_key_and_resume_continues_route(catalog: Catalog) -> None:
    field = simple_field(
        "hold_field",
        routes=(Route("hold_route", "walk", steps=(RouteStep("hold", "w", 500),), arrival_timeout_ms=5000),),
    )
    h = make_harness(catalog, field=field)
    assert h.engine.pause() is False  # cannot pause while IDLE
    assert h.engine.resume() is False
    assert h.start()
    h.tick()
    assert h.engine.state == SessionState.NAVIGATING
    assert h.controller.held_keys == {"w"}
    assert [a.kind for a in h.controller.actions] == ["key_down"]

    assert h.engine.pause() is True
    assert h.engine.state == SessionState.PAUSED
    assert h.controller.held_keys == set()
    assert [a.kind for a in h.controller.actions] == ["key_down", "key_up", "release_all"]
    grabs_at_pause = h.capture.grabs
    h.clock.advance(10.0)
    h.tick()  # paused: only focus is checked, no capture/input
    assert h.engine.state == SessionState.PAUSED
    assert h.capture.grabs == grabs_at_pause
    assert [a.kind for a in h.controller.actions] == ["key_down", "key_up", "release_all"]
    assert h.engine.pause() is False  # already paused

    assert h.engine.resume() is True
    assert h.engine.state == SessionState.NAVIGATING
    h.tick()
    assert h.controller.held_keys == {"w"}
    assert [a.kind for a in h.controller.actions] == [
        "key_down",
        "key_up",
        "release_all",
        "key_down",
    ]
    h.tick(0.49)
    assert h.engine.state == SessionState.NAVIGATING
    h.tick(0.02)  # 500 ms hold elapsed since restart; arrival immediately follows
    assert h.engine.state == SessionState.FARMING
    assert h.controller.held_keys == set()
    assert h.engine.stats.snapshot()["pauses"] == 1
    assert len(h.events(EventKind.PAUSED)) == 1 and len(h.events(EventKind.RESUMED)) == 1
    assert h.events(EventKind.FAULT) == []


def test_focus_loss_stops_safely_releases_inputs_and_uses_recovering_state(catalog: Catalog) -> None:
    field = simple_field(
        "hold_field",
        routes=(Route("hold_route", "walk", steps=(RouteStep("hold", "w", 1000),), arrival_timeout_ms=5000),),
    )
    h = make_harness(catalog, field=field)
    assert h.start()
    h.tick()
    assert h.controller.held_keys == {"w"}
    h.focus.focused = False
    h.tick(0.1)
    assert h.engine.state == SessionState.STOPPED
    assert h.controller.held_keys == set()
    assert h.engine.state_machine.history[-2].to_state == SessionState.RECOVERING
    stats = h.engine.stats.snapshot()
    assert stats["errors"] == 1 and stats["recoveries"] == 1
    faults = h.events(EventKind.FAULT)
    assert len(faults) == 1 and faults[0]["data"]["fault"] == "focus_lost"
    assert any(a.kind == "release_all" for a in h.controller.actions)
    assert h.engine.stop() is False  # already stopped
    grabs = h.capture.grabs
    h.tick(0.5)
    assert h.capture.grabs == grabs  # no capture in STOPPED


def test_focus_monitor_exception_is_treated_as_focus_fault(catalog: Catalog) -> None:
    h = make_harness(catalog)
    h.focus.raise_error = True
    assert h.start()
    h.tick()
    assert h.engine.state == SessionState.STOPPED
    fault = h.events(EventKind.FAULT)[0]
    assert fault["data"]["fault"] == "focus_lost" and "focus monitor error" in fault["message"]
    assert h.engine.stats.snapshot()["errors"] == 1


def test_focus_grace_allows_switching_from_gui_to_game_before_requiring_focus(catalog: Catalog) -> None:
    field = simple_field(
        "hold_field",
        routes=(Route("hold_route", "walk", steps=(RouteStep("hold", "w", 1000),), arrival_timeout_ms=5000),),
    )
    focus = MutableFocusMonitor(False)
    h = make_harness(catalog, field=field, focus=focus, focus_grace_s=1.0)
    assert h.start()
    # GUI/terminal still owns focus: engine waits, sends no input and grabs no frames.
    h.tick(0.0)
    assert h.engine.state == SessionState.NAVIGATING
    assert h.controller.actions == []
    assert h.capture.grabs == 0
    assert len(h.events(EventKind.WAITING_FOR_FOCUS)) == 1
    h.tick(0.5)
    assert h.engine.state == SessionState.NAVIGATING
    assert h.controller.actions == []
    assert len(h.events(EventKind.WAITING_FOR_FOCUS)) == 1

    # User switches to the game window within the grace period.
    focus.focused = True
    h.tick(0.01)  # t=0.51, focus acquired and movement starts immediately
    assert h.engine.state == SessionState.NAVIGATING
    assert h.controller.held_keys == {"w"}
    assert h.capture.grabs == 1
    assert len(h.events(EventKind.FOCUS_ACQUIRED)) == 1
    assert h.events(EventKind.FAULT) == []

    # After focus was acquired, losing it stops immediately (grace no longer applies).
    focus.focused = False
    h.tick(0.01)
    assert h.engine.state == SessionState.STOPPED
    assert h.controller.held_keys == set()
    assert h.events(EventKind.FAULT)[-1]["data"]["fault"] == "focus_lost"


def test_focus_grace_expires_into_safe_stop_if_focus_never_acquired(catalog: Catalog) -> None:
    field = simple_field(
        "hold_field",
        routes=(Route("hold_route", "walk", steps=(RouteStep("hold", "w", 1000),), arrival_timeout_ms=5000),),
    )
    h = make_harness(catalog, field=field, focus=MutableFocusMonitor(False), focus_grace_s=0.3)
    assert h.start()
    h.tick(0.0)
    h.tick(0.29)
    assert h.engine.state == SessionState.NAVIGATING and h.controller.actions == []
    h.tick(0.02)  # t=0.31 >= grace 0.3
    assert h.engine.state == SessionState.STOPPED
    assert h.controller.actions == [] or all(a.kind == "release_all" for a in h.controller.actions)
    assert h.controller.held_keys == set()
    assert h.events(EventKind.FAULT)[-1]["data"]["fault"] == "focus_lost"
    assert h.engine.stats.snapshot()["errors"] == 1
    assert h.capture.grabs == 0


def test_focus_loss_while_paused_or_on_resume_safely_stops(catalog: Catalog) -> None:
    # Focus lost while paused; engine tick still checks focus.
    h = make_harness(catalog)
    assert h.start()
    h.tick()  # arrives FARMING
    assert h.engine.pause() is True
    h.focus.focused = False
    h.tick()
    assert h.engine.state == SessionState.STOPPED
    assert h.engine.state_machine.history[-2].to_state == SessionState.RECOVERING
    assert h.events(EventKind.FAULT)[0]["data"]["fault"] == "focus_lost"

    # Focus lost while paused; resume must refuse and stop safely.
    h2 = make_harness(catalog)
    assert h2.start()
    h2.tick()
    assert h2.engine.pause() is True
    h2.focus.focused = False
    assert h2.engine.resume() is False
    assert h2.engine.state == SessionState.STOPPED
    assert h2.events(EventKind.FAULT)[0]["data"]["fault"] == "focus_lost"
    assert h2.engine.stats.snapshot()["errors"] == 1


def test_capture_unavailable_and_capture_errors_stop_safely(catalog: Catalog) -> None:
    h = make_harness(catalog)
    assert h.start()
    h.capture.set_available(False) if hasattr(h.capture, "set_available") else setattr(h.capture, "available", False)
    h.tick()
    assert h.engine.state == SessionState.STOPPED
    fault = h.events(EventKind.FAULT)[0]
    assert fault["data"]["fault"] == "capture_unavailable"
    assert h.engine.state_machine.history[-2].to_state == SessionState.RECOVERING
    assert any(a.kind == "release_all" for a in h.controller.actions)
    assert h.engine.stats.snapshot()["errors"] == 1

    # A capture backend exception is wrapped and handled the same way.
    def broken_provider():
        raise RuntimeError("capture device lost")

    clock = SimClock()
    capture = CallableCapture(broken_provider, clock=clock)
    h2 = make_harness(catalog, capture=capture, clock=clock)
    assert h2.start()
    h2.tick()
    assert h2.engine.state == SessionState.STOPPED
    fault2 = h2.events(EventKind.FAULT)[0]
    assert fault2["data"]["fault"] == "capture_unavailable"
    assert "capture device lost" in fault2["message"]


def test_input_error_during_navigation_stops_safely(catalog: Catalog) -> None:
    field = simple_field(
        "tap_field",
        routes=(Route("tap_route", "walk", steps=(RouteStep("tap", "w"),), arrival_timeout_ms=2000),),
    )
    h = make_harness(catalog, field=field)
    h.controller.fail_next("tap_key")
    assert h.start()
    h.tick()
    assert h.engine.state == SessionState.STOPPED
    fault = h.events(EventKind.FAULT)[0]
    assert fault["data"]["fault"] == "input_error" and "simulated tap_key failure" in fault["message"]
    assert (h.engine.state_machine.history[-2].to_state) == SessionState.RECOVERING
    assert h.controller.held_keys == set()
    assert any(a.kind == "release_all" for a in h.controller.actions)


def test_input_error_on_collect_click_stops_safely_without_verification(catalog: Catalog) -> None:
    controller = SimulatedController(initial_cursor=(320.0, 180.0))
    observation = make_observation("focus", 320, 180)
    h = make_harness(
        catalog,
        controller=controller,
        detector=ScriptedDetector([[observation]]),
    )
    controller.fail_next("click")
    assert h.start()
    h.tick()  # FARMING
    h.tick()  # TARGETING
    h.tick()  # COLLECTING transition then click raises
    assert h.engine.state == SessionState.STOPPED
    assert h.events(EventKind.COLLECT_ATTEMPT)  # attempt was journaled before the failed click
    assert h.events(EventKind.COLLECT_UNCONFIRMED) == []
    assert h.events(EventKind.COLLECT_CONFIRMED) == []
    assert h.events(EventKind.FAULT)[0]["data"]["fault"] == "input_error"
    assert any(a.kind == "release_all" for a in controller.actions)
    assert controller.held_keys == set()


def test_landmark_confirmation_can_arrive_early_and_release_key(catalog: Catalog) -> None:
    field = simple_field(
        "landmark_field",
        routes=(
            Route(
                "landmark_route",
                "walk",
                steps=(RouteStep("hold", "w", 1000), RouteStep("tap", "space")),
                arrival_landmark="field_gate",
                arrival_timeout_ms=2000,
            ),
        ),
    )

    def landmarks_for(frame: Frame):
        return [] if landmarks.calls == 0 else ["field_gate"]

    landmarks = LandmarkScript(landmarks_for)
    h = make_harness(catalog, field=field, landmarks=landmarks)
    assert h.start()
    h.tick()
    assert h.engine.state == SessionState.NAVIGATING
    assert h.controller.held_keys == {"w"}
    assert landmarks.calls == 1
    h.tick(0.1)
    assert h.engine.state == SessionState.FARMING
    assert h.controller.held_keys == set()
    arrived = h.events(EventKind.NAVIGATION_ARRIVED)[0]
    assert arrived["data"]["landmark_confirmed"] is True
    assert arrived["data"]["steps_completed"] == 0
    assert [a.kind for a in h.controller.actions] == ["key_down", "key_up"]
    assert h.events(EventKind.FAULT) == []


def test_missing_landmark_times_out_to_safe_stop(catalog: Catalog) -> None:
    field = simple_field(
        "landmark_field",
        routes=(
            Route(
                "landmark_route",
                "walk",
                steps=(RouteStep("tap", "w"),),
                arrival_landmark="field_gate",
                arrival_timeout_ms=300,
            ),
        ),
    )
    h = make_harness(catalog, field=field, landmarks=LandmarkScript([]))
    assert h.start()
    h.tick()
    assert h.engine.state == SessionState.NAVIGATING
    h.tick(0.2)
    assert h.engine.state == SessionState.NAVIGATING
    h.tick(0.15)  # total 350 ms > 300 ms
    assert h.engine.state == SessionState.STOPPED
    fault = h.events(EventKind.FAULT)[0]
    assert fault["data"]["fault"] == "orientation_lost" and "field_gate" in fault["message"]
    assert h.engine.state_machine.history[-2].to_state == SessionState.RECOVERING
    assert any(a.kind == "release_all" for a in h.controller.actions)
    assert h.engine.stats.snapshot()["errors"] == 1


def test_landmark_detector_exception_becomes_vision_fault(catalog: Catalog) -> None:
    field = simple_field(
        "landmark_field",
        routes=(Route("r", "walk", steps=(RouteStep("tap", "w"),), arrival_landmark="gate"),),
    )

    def broken(frame):
        raise RuntimeError("landmark backend exploded")

    h = make_harness(catalog, field=field, landmarks=LandmarkScript(broken))
    assert h.start()
    h.tick()
    assert h.engine.state == SessionState.STOPPED
    fault = h.events(EventKind.FAULT)[0]
    assert fault["data"]["fault"] == "vision_error"
    assert "landmark detector failed" in fault["message"]


def test_route_selection_changes_with_field_and_cannon_toggle(catalog: Catalog) -> None:
    dual = FieldDefinition(
        "dual_field",
        "Dual",
        routes=(
            Route("dual_walk", "walk", steps=()),
            Route("dual_cannon", "cannon", steps=()),
        ),
    )
    walk_only = FieldDefinition("walk_only", "Walk only", routes=(Route("only_walk", "walk", steps=()),))
    small_catalog = catalog_with_fields(catalog, [dual, walk_only], token_ids=TOKEN_IDS)
    controller = SimulatedController()
    clock = SimClock()
    journal = EventJournal(None)
    engine = Engine(
        catalog=small_catalog,
        capture=ScriptedCapture(lambda: make_frame(timestamp=clock()), clock=clock),
        controller=controller,
        detector=ScriptedDetector([[]]),
        clock=clock,
        journal=journal,
    )

    walk_profile = profile_for(small_catalog, field_id="dual_field", cannon=False)
    assert engine.start(walk_profile)
    assert engine.route is not None and engine.route.id == "dual_walk"
    assert engine.stop()
    assert engine.state == SessionState.STOPPED

    cannon_profile = profile_for(small_catalog, field_id="dual_field", cannon=True)
    assert engine.start(cannon_profile)
    assert engine.route is not None and engine.route.id == "dual_cannon"
    assert engine.stop()

    fallback_profile = profile_for(small_catalog, field_id="walk_only", cannon=True)
    assert engine.start(fallback_profile)
    assert engine.route is not None and engine.route.id == "only_walk"
    assert engine.stop()

    selected = [entry["data"]["route_id"] for entry in journal.entries if entry["kind"] == EventKind.ROUTE_SELECTED]
    assert selected == ["dual_walk", "dual_cannon", "only_walk"]
    methods = [entry["data"]["route_method"] for entry in journal.entries if entry["kind"] == EventKind.ROUTE_SELECTED]
    assert methods == ["walk", "cannon", "walk"]
    # Controller never moved: real commands are issued only on ticks, and routes are empty.
    assert controller.actions == [] or all(a.kind == "release_all" for a in controller.actions)
    # Stats reset on each new start.
    assert engine.stats.snapshot()["navigation_started"] == 1


def test_start_without_route_fails_safely_and_can_retry(catalog: Catalog) -> None:
    field = FieldDefinition("empty_field", "Empty")
    h = make_harness(catalog, field=field)
    assert h.start() is False
    assert h.engine.state == SessionState.STOPPED
    assert h.states() == ["STOPPED"]
    fault = h.events(EventKind.FAULT)[0]
    assert fault["data"]["fault"] == "route_unavailable"
    assert h.engine.stats.snapshot()["errors"] == 1
    assert all(a.kind == "release_all" for a in h.controller.actions)
    assert h.controller.release_all_calls == 1
    assert h.start() is False  # retry from STOPPED still fails safely
    assert h.engine.state == SessionState.STOPPED
    assert len(h.events(EventKind.FAULT)) == 2


def test_invalid_profile_raises_without_touching_state(catalog: Catalog) -> None:
    h = make_harness(catalog)
    bad = h.profile.copy()
    bad.field_id = "unknown_field"
    with pytest.raises(ConfigError, match="unknown field_id"):
        h.engine.start(bad)
    assert h.engine.state == SessionState.IDLE
    assert h.engine.state_machine.history == []
    assert h.engine.stats.snapshot()["errors"] == 0


def test_start_while_active_is_rejected(catalog: Catalog) -> None:
    h = make_harness(catalog)
    assert h.start()
    with pytest.raises(InvalidTransitionError, match="cannot start"):
        h.start()
    assert h.engine.state == SessionState.NAVIGATING


def test_detector_factory_error_is_a_safe_start_failure(catalog: Catalog) -> None:
    small_catalog = catalog_with_fields(catalog, [simple_field()], token_ids=TOKEN_IDS)
    profile = profile_for(small_catalog)
    clock = SimClock()
    journal = EventJournal(None)
    controller = SimulatedController()
    seen_profiles: list[Profile] = []

    def factory(p: Profile):
        seen_profiles.append(p)
        raise RuntimeError("template directory missing")

    engine = Engine(
        catalog=small_catalog,
        capture=ScriptedCapture(lambda: make_frame(timestamp=clock()), clock=clock),
        controller=controller,
        detector_factory=factory,
        clock=clock,
        journal=journal,
    )
    assert engine.start(profile) is False
    assert engine.state == SessionState.STOPPED
    assert seen_profiles and seen_profiles[0].field_id == profile.field_id
    fault = [e for e in journal.entries if e["kind"] == EventKind.FAULT][0]
    assert fault["data"]["fault"] == "vision_error"
    assert any(a.kind == "release_all" for a in controller.actions)


def test_engine_uses_detector_factory_built_from_profile(catalog: Catalog) -> None:
    small_catalog = catalog_with_fields(catalog, [simple_field()], token_ids=TOKEN_IDS)
    profile = profile_for(small_catalog, confidence_threshold=0.93)
    clock = SimClock()
    controller = SimulatedController()
    created: list[ScriptedDetector] = []

    def factory(p: Profile):
        detector = ScriptedDetector([[]])
        created.append(detector)
        return detector

    engine = Engine(
        catalog=small_catalog,
        capture=ScriptedCapture(lambda: make_frame(timestamp=clock()), clock=clock),
        controller=controller,
        detector_factory=factory,
        clock=clock,
        journal=EventJournal(None),
    )
    assert engine.start(profile)
    engine.tick()
    assert len(created) == 1 and created[0].calls == 0  # NAVIGATING only checks landmarks


def test_priority_selection_ignores_disabled_and_picks_highest_enabled(catalog: Catalog) -> None:
    controller = SimulatedController(initial_cursor=(0.0, 0.0))
    observations = [
        make_observation("focus", 100, 100, confidence=0.99),
        make_observation("red_bomb", 500, 100, confidence=0.95),
        make_observation("blue_bomb", 320, 180, confidence=0.99),
    ]
    h = make_harness(
        catalog,
        priorities={"focus": (True, 50), "red_bomb": (True, 80), "blue_bomb": (False, 100)},
        detector=ScriptedDetector([observations]),
        controller=controller,
        max_step_px=1.0,
    )
    assert h.start()
    h.tick()  # NAVIGATING -> FARMING
    h.tick()  # FARMING selects
    assert h.engine.state == SessionState.TARGETING
    assert h.engine.target is not None and h.engine.target.token_type == "red_bomb"
    selected = h.events(EventKind.TARGET_SELECTED)[0]
    assert selected["data"]["target"]["token_type"] == "red_bomb"
    assert selected["data"]["target"]["priority"] == 80


def test_target_switching_respects_margin_cooldown_and_current_lost(catalog: Catalog) -> None:
    focus_obs = make_observation("focus", 300, 180, confidence=0.96)
    bomb_obs = make_observation("red_bomb", 520, 100, confidence=0.96)
    # First token detection happens after arrival: FARMING sees focus only;
    # subsequent TARGETING ticks see both tokens; the final tick sees nothing.
    script = [
        [focus_obs],
        [focus_obs, bomb_obs],
        [focus_obs, bomb_obs],
        [focus_obs, bomb_obs],
        [],
    ]
    h = make_harness(
        catalog,
        priorities={"focus": (True, 30), "red_bomb": (True, 80)},
        detector=ScriptedDetector(script),
        controller=SimulatedController(initial_cursor=(0.0, 0.0)),
        max_step_px=1.0,
        switch_margin=10,
        min_switch_interval_ms=500,
    )
    assert h.start()
    h.tick()  # t=0 NAVIGATING -> FARMING
    h.tick()  # t=0 FARMING selects focus, last_switch_at=0
    assert h.engine.state == SessionState.TARGETING
    assert h.engine.target is not None and h.engine.target.token_type == "focus"

    h.tick(0.1)  # both visible, cooldown blocks switch to higher priority red_bomb
    assert h.engine.target is not None and h.engine.target.token_type == "focus"
    assert h.engine.stats.snapshot()["target_switches"] == 0

    h.tick(0.2)  # t=0.3, still within cooldown
    assert h.engine.target is not None and h.engine.target.token_type == "focus"

    h.tick(0.3)  # t=0.6, priority gain 50 >= margin 10 and cooldown elapsed
    assert h.engine.target is not None and h.engine.target.token_type == "red_bomb"
    assert h.engine.stats.snapshot()["target_switches"] == 1
    switched = h.events(EventKind.TARGET_SWITCHED)
    assert len(switched) == 1
    assert switched[0]["data"]["from"]["token_type"] == "focus"
    assert switched[0]["data"]["to"]["token_type"] == "red_bomb"
    assert switched[0]["data"]["reason"] == "higher_priority"

    h.tick(0.05)  # target lost next frame
    assert h.engine.state == SessionState.FARMING
    assert h.engine.target is None
    lost = h.events(EventKind.TARGET_LOST)
    assert len(lost) == 1 and lost[0]["data"]["last_target"]["token_type"] == "red_bomb"


def test_unconfirmed_collections_are_counted_separately_and_retries_are_bounded(catalog: Catalog) -> None:
    controller = SimulatedController(initial_cursor=(320.0, 180.0))
    static_image = np.full((360, 640, 3), 40, dtype=np.uint8)
    present = {"value": True}
    observation = make_observation("focus", 320, 180, confidence=0.96)
    detector = ScriptedDetector(lambda frame, index: [observation] if present["value"] else [])

    h = make_harness(
        catalog,
        controller=controller,
        capture=ScriptedCapture(lambda: static_image.copy()),
        detector=detector,
        collect_action_ms=0,
        verify_min_scene_change=0.02,
        max_collect_attempts=2,
        retry_cooldown_ms=500,
        stale_after_ms=400,
    )
    assert h.start()
    h.tick()  # FARMING
    h.tick()  # TARGETING
    h.tick()  # COLLECTING (click #1)
    assert h.engine.state == SessionState.COLLECTING
    h.tick()  # VERIFYING
    assert h.engine.state == SessionState.VERIFYING
    h.tick()  # unconfirmed #1
    assert h.engine.state == SessionState.FARMING
    stats = h.engine.stats.snapshot()
    assert stats["collect_attempts"] == 1
    assert stats["confirmed_collections"] == 0 and stats["unconfirmed_collections"] == 1
    first = h.events(EventKind.COLLECT_UNCONFIRMED)[0]
    assert first["data"]["verification"]["confirmed"] is False
    assert first["data"]["verification"]["reason"] == "target_still_visible"
    assert first["data"]["verification"]["target_still_present"] is True
    assert first["data"]["attempt"] == 1 and first["data"]["suppressed"] is False

    # Retry cooldown prevents immediate command repetition.
    h.tick(0.1)
    assert h.engine.state == SessionState.FARMING
    assert len([a for a in controller.actions if a.kind == "click"]) == 1
    h.tick(0.3)  # t=0.4 still cooling down
    assert h.engine.state == SessionState.FARMING
    h.tick(0.1)  # t=0.5 cooldown elapsed -> select again
    assert h.engine.state == SessionState.TARGETING
    h.tick()  # click #2
    assert h.engine.state == SessionState.COLLECTING
    assert len([a for a in controller.actions if a.kind == "click"]) == 2
    h.tick()  # VERIFYING
    h.tick()  # unconfirmed #2 -> attempts exhausted
    unconfirmed = h.events(EventKind.COLLECT_UNCONFIRMED)
    assert len(unconfirmed) == 2 and unconfirmed[1]["data"]["suppressed"] is True
    assert h.engine.stats.snapshot()["collect_attempts"] == 2

    # Target is still visible: no third attempt regardless of how long we wait.
    for _ in range(4):
        h.tick(1.0)
        assert h.engine.state == SessionState.FARMING
    assert len([a for a in controller.actions if a.kind == "click"]) == 2
    assert h.engine.stats.snapshot()["collect_attempts"] == 2
    assert h.engine.stats.snapshot()["unconfirmed_collections"] == 2

    # Once the target is absent longer than the stale window, the failure record is
    # forgotten; a new occurrence can be attempted again (bounded per occurrence).
    present["value"] = False
    h.tick(0.5)  # absent > stale_after_ms (400 ms)
    assert h.engine.state == SessionState.FARMING
    present["value"] = True
    h.tick(0.01)
    assert h.engine.state == SessionState.TARGETING
    h.tick(0.01)
    assert h.engine.state == SessionState.COLLECTING
    assert len([a for a in controller.actions if a.kind == "click"]) == 3
    assert h.engine.stats.snapshot()["collect_attempts"] == 3


def test_pause_during_targeting_does_not_expire_timeout_on_resume(catalog: Catalog) -> None:
    controller = SimulatedController(initial_cursor=(0.0, 0.0))
    observation = make_observation("focus", 320, 180, confidence=0.96)
    h = make_harness(
        catalog,
        detector=ScriptedDetector([[observation]]),
        controller=controller,
        max_step_px=1.0,
        targeting_timeout_ms=200,
    )
    assert h.start()
    h.tick()  # FARMING
    h.tick()  # TARGETING at t=0
    assert h.engine.state == SessionState.TARGETING
    assert h.engine.pause() is True
    assert h.engine.state == SessionState.PAUSED
    assert controller.held_keys == set()
    h.clock.advance(10.0)
    h.tick()  # paused tick
    assert h.engine.state == SessionState.PAUSED
    assert h.engine.resume() is True
    assert h.engine.state == SessionState.TARGETING
    h.tick()  # timeout deadline shifted by pause duration
    assert h.engine.state == SessionState.TARGETING
    assert h.events(EventKind.FAULT) == []
    # Without pause, the timeout still triggers when targeting really stalls.
    h.tick(0.25)
    assert h.engine.state == SessionState.STOPPED
    fault = h.events(EventKind.FAULT)[0]
    assert fault["data"]["fault"] == "stuck"


def test_stuck_target_approach_stops_safely(catalog: Catalog) -> None:
    observation = make_observation("focus", 500, 180, confidence=0.96)
    h = make_harness(
        catalog,
        detector=ScriptedDetector([[observation]]),
        controller=SimulatedController(initial_cursor=(0.0, 0.0)),
        max_step_px=1.0,
        targeting_timeout_ms=100,
    )
    assert h.start()
    h.tick()  # FARMING
    h.tick()  # TARGETING
    h.tick(0.15)
    assert h.engine.state == SessionState.STOPPED
    fault = h.events(EventKind.FAULT)[0]
    assert fault["data"]["fault"] == "stuck"
    assert h.engine.state_machine.history[-2].to_state == SessionState.RECOVERING
    assert any(a.kind == "release_all" for a in h.controller.actions)


def test_emergency_stop_releases_inputs_immediately_and_allows_restart(catalog: Catalog) -> None:
    field = simple_field(
        "hold_field",
        routes=(Route("hold_route", "walk", steps=(RouteStep("hold", "w", 1000),), arrival_timeout_ms=5000),),
    )
    h = make_harness(catalog, field=field)
    assert h.start()
    h.tick()
    assert h.controller.held_keys == {"w"}
    assert h.engine.emergency_stop("operator_panic")
    assert h.engine.state == SessionState.STOPPED
    assert h.controller.held_keys == set()
    assert h.engine.stats.snapshot()["emergency_stops"] == 1
    stopped = h.events(EventKind.STOPPED)
    assert len(stopped) == 1 and stopped[0]["data"]["emergency"] is True
    assert stopped[0]["data"]["reason"] == "operator_panic"
    release_calls = h.controller.release_all_calls
    h.tick(0.5)
    assert h.controller.release_all_calls == release_calls  # no repeated cleanup/input
    assert h.engine.emergency_stop() is False  # already stopped
    # STOPPED can be followed by a fresh session.
    assert h.start() is True
    assert h.engine.state == SessionState.NAVIGATING
    assert h.engine.stats.snapshot()["navigation_started"] == 1
    assert h.engine.stats.snapshot()["emergency_stops"] == 0


def test_stop_from_active_and_paused_releases_inputs(catalog: Catalog) -> None:
    field = simple_field(
        "hold_field",
        routes=(Route("hold_route", "walk", steps=(RouteStep("hold", "w", 1000),), arrival_timeout_ms=5000),),
    )
    h = make_harness(catalog, field=field)
    assert h.start()
    h.tick()
    assert h.controller.held_keys == {"w"}
    assert h.engine.pause() is True
    # Hold key was already released on pause; stop from PAUSED must still work.
    assert h.engine.stop() is True
    assert h.engine.state == SessionState.STOPPED
    assert h.controller.held_keys == set()
    assert h.events(EventKind.STOPPED)[0]["data"]["emergency"] is False
    assert h.engine.stop() is False


def test_unknown_state_or_internal_exception_goes_to_safe_stop(catalog: Catalog) -> None:
    # Inject a misbehaving detector that returns a non-Observation object.
    class BadDetector:
        def detect(self, frame):
            return ["not an observation"]

    h = make_harness(catalog, detector=BadDetector())
    # Arrive at FARMING first, then trigger token detection.
    assert h.start()
    h.tick()  # FARMING
    assert h.engine.state == SessionState.FARMING
    h.tick()  # BadDetector runs in FARMING
    assert h.engine.state == SessionState.STOPPED
    fault = h.events(EventKind.FAULT)[-1]
    assert fault["data"]["fault"] == "vision_error"
    assert any(a.kind == "release_all" for a in h.controller.actions)

    # Simulate an impossible state by monkeypatching the state machine transition
    # to reject the next move; the engine must still land in STOPPED safely.
    field = simple_field(
        "hold_field",
        routes=(Route("hold_route", "walk", steps=(RouteStep("hold", "w", 1000),), arrival_timeout_ms=5000),),
    )
    h2 = make_harness(catalog, field=field)
    assert h2.start()
    original_transition = h2.engine.state_machine.transition
    calls = {"n": 0}

    def failing_transition(next_state, reason="", timestamp=0.0):
        calls["n"] += 1
        if next_state == SessionState.FARMING:
            raise InvalidTransitionError("simulated corrupted state")
        return original_transition(next_state, reason, timestamp)

    # Let arrival reach the point where the engine wants to transition to FARMING.
    h2.engine.state_machine.transition = failing_transition  # type: ignore[method-assign]
    h2.tick()  # press and hold route key at t=0
    h2.tick(1.1)  # hold finishes and navigator reports arrived -> transition fails
    assert h2.engine.state == SessionState.STOPPED
    assert calls["n"] >= 1
    assert h2.engine.stats.snapshot()["errors"] == 1
    assert any(a.kind == "release_all" for a in h2.controller.actions)
