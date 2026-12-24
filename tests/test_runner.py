from __future__ import annotations

import time

import numpy as np
import pytest

from capture import CallableCapture, Frame
from config import Catalog, Route, RouteStep
from controller import SimulatedController
from engine import Engine, EngineRunner, EventKind, SessionState
from telemetry import EventJournal
from tests.helpers import (
    MutableFocusMonitor,
    ScriptedCapture,
    ScriptedDetector,
    catalog_with_fields,
    make_frame,
    make_observation,
    profile_for,
    simple_field,
)


def wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


def _hold_setup(catalog: Catalog):
    field = simple_field(
        "hold_field",
        routes=(Route("hold_route", "walk", steps=(RouteStep("hold", "w", 5000),), arrival_timeout_ms=10000),),
    )
    small = catalog_with_fields(catalog, [field], token_ids=["focus", "red_bomb"])
    profile = profile_for(small, field_id="hold_field")
    controller = SimulatedController()
    journal = EventJournal(None)
    engine = Engine(
        catalog=small,
        capture=CallableCapture(lambda: make_frame(timestamp=time.monotonic())),
        controller=controller,
        detector=ScriptedDetector([[]]),
        focus_monitor=MutableFocusMonitor(True),
        journal=journal,
        clock=time.monotonic,
    )
    return engine, profile, controller, journal


def test_runner_start_pause_resume_stop_and_shutdown(catalog: Catalog) -> None:
    engine, profile, controller, journal = _hold_setup(catalog)
    runner = EngineRunner(engine, tick_interval_s=0.005)
    try:
        runner.start(profile)
        assert wait_until(lambda: engine.state == SessionState.NAVIGATING and controller.held_keys == {"w"})
        assert engine.route is not None and engine.route.id == "hold_route"

        runner.pause()
        assert wait_until(lambda: engine.state == SessionState.PAUSED)
        assert controller.held_keys == set()
        pause_actions = len(controller.actions)
        time.sleep(0.08)
        assert engine.state == SessionState.PAUSED
        assert len(controller.actions) == pause_actions  # no commands while paused
        assert engine.stats.snapshot()["pauses"] == 1

        runner.resume()
        assert wait_until(lambda: engine.state == SessionState.NAVIGATING and controller.held_keys == {"w"})

        runner.stop()
        assert wait_until(lambda: engine.state == SessionState.STOPPED)
        assert controller.held_keys == set()
        assert wait_until(lambda: any(e["kind"] == EventKind.STOPPED and not e["data"]["emergency"] for e in journal.entries))
        # A new session can be started on the same runner.
        runner.start(profile)
        assert wait_until(lambda: engine.state == SessionState.NAVIGATING and controller.held_keys == {"w"})
        runner.stop()
        assert wait_until(lambda: engine.state == SessionState.STOPPED)
    finally:
        runner.shutdown()
    assert not runner.is_worker_alive
    assert controller.held_keys == set()
    with pytest.raises(RuntimeError, match="shut down"):
        runner.start(profile)


def test_runner_emergency_stop_is_processed_and_releases_input(catalog: Catalog) -> None:
    engine, profile, controller, journal = _hold_setup(catalog)
    runner = EngineRunner(engine, tick_interval_s=0.005)
    try:
        runner.start(profile)
        assert wait_until(lambda: engine.state == SessionState.NAVIGATING and controller.held_keys == {"w"})
        runner.emergency_stop("panic_button")
        assert wait_until(lambda: engine.state == SessionState.STOPPED, timeout=1.0)
        assert controller.held_keys == set()
        stopped = [e for e in journal.entries if e["kind"] == EventKind.STOPPED]
        assert len(stopped) == 1 and stopped[0]["data"]["emergency"] is True
        assert stopped[0]["data"]["reason"] == "panic_button"
        assert engine.stats.snapshot()["emergency_stops"] == 1
        count = len(controller.actions)
        time.sleep(0.05)
        assert len(controller.actions) == count
    finally:
        runner.shutdown()


def test_runner_full_farming_cycle_in_background(catalog: Catalog) -> None:
    small = catalog_with_fields(catalog, [simple_field()], token_ids=["focus", "red_bomb"])
    profile = profile_for(small, collect_action_ms=10, verify_min_scene_change=0.01)
    controller = SimulatedController(initial_cursor=(320.0, 180.0))
    before = np.full((360, 640, 3), 25, dtype=np.uint8)
    after = before.copy()
    after[:80, :] = 230
    clicked = lambda: any(a.kind == "click" for a in controller.actions)
    capture = ScriptedCapture(
        lambda: Frame(after.copy() if clicked() else before.copy(), timestamp=time.monotonic()),
        clock=time.monotonic,
    )
    observation = make_observation("focus", 320, 180, confidence=0.97)
    detector = ScriptedDetector(lambda frame, index: [] if clicked() else [observation])
    journal = EventJournal(None)
    engine = Engine(
        catalog=small,
        capture=capture,
        controller=controller,
        detector=detector,
        focus_monitor=MutableFocusMonitor(True),
        journal=journal,
        clock=time.monotonic,
    )
    runner = EngineRunner(engine, tick_interval_s=0.005)
    try:
        runner.start(profile)
        assert wait_until(
            lambda: engine.stats.snapshot()["confirmed_collections"] == 1
            and engine.state == SessionState.FARMING,
            timeout=2.0,
        )
        states = [
            e["data"]["to"] for e in journal.entries if e["kind"] == EventKind.STATE_CHANGED
        ]
        assert states[:6] == ["NAVIGATING", "FARMING", "TARGETING", "COLLECTING", "VERIFYING", "FARMING"]
        stats = engine.stats.snapshot()
        assert stats["collect_attempts"] == 1
        assert stats["confirmed_collections"] == 1 and stats["unconfirmed_collections"] == 0
        runner.stop()
        assert wait_until(lambda: engine.state == SessionState.STOPPED)
    finally:
        runner.shutdown()
    assert controller.held_keys == set()


def test_runner_command_error_is_reported_without_crashing_worker(catalog: Catalog) -> None:
    small = catalog_with_fields(catalog, [simple_field()], token_ids=["focus"])
    profile = profile_for(small)
    journal = EventJournal(None)
    controller = SimulatedController()
    engine = Engine(
        catalog=small,
        capture=CallableCapture(lambda: make_frame(timestamp=time.monotonic())),
        controller=controller,
        detector=ScriptedDetector([[]]),
        focus_monitor=MutableFocusMonitor(True),
        journal=journal,
        clock=time.monotonic,
    )
    runner = EngineRunner(engine, tick_interval_s=0.005)
    try:
        bad = profile.copy()
        bad.field_id = "no_such_field"
        runner.start(bad)
        assert wait_until(lambda: any(e["kind"] == EventKind.FAULT for e in journal.entries), timeout=1.0)
        fault = [e for e in journal.entries if e["kind"] == EventKind.FAULT][-1]
        assert fault["data"]["fault"] == "command_error"
        assert engine.state == SessionState.IDLE
        assert runner.is_worker_alive
        # Worker still processes later valid commands. The test field's route is
        # instantaneous, so the session may already have reached FARMING.
        runner.start(profile)
        assert wait_until(lambda: engine.state in (SessionState.NAVIGATING, SessionState.FARMING))
        runner.stop()
        assert wait_until(lambda: engine.state == SessionState.STOPPED)
    finally:
        runner.shutdown()
