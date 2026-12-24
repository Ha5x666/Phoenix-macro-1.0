from __future__ import annotations

import pytest

from config import FieldDefinition, Route, RouteStep
from controller import SimulatedController
from navigation import (
    OrientationLostError,
    RouteNavigator,
    RouteUnavailableError,
    TargetNavigator,
    select_route,
)
from tests.helpers import SimClock


def _walk_route(**overrides) -> Route:
    config = dict(
        id="r",
        method="walk",
        steps=(
            RouteStep("hold", "w", 500),
            RouteStep("wait", duration_ms=200),
            RouteStep("tap", "space"),
            RouteStep("click", button="right"),
        ),
        arrival_timeout_ms=2000,
    )
    config.update(overrides)
    return Route(**config)


def test_route_selection_respects_cannon_toggle_and_fallbacks(catalog) -> None:
    pine = catalog.field("pine_field")
    dandelion = catalog.field("dandelion_field")
    assert select_route(pine, cannon_enabled=False).id == "pine_field_walk"
    assert select_route(pine, cannon_enabled=True).id == "pine_field_cannon"
    # No cannon route on dandelion: enabled falls back to walking, disabled uses walking.
    assert select_route(dandelion, cannon_enabled=True).id == "dandelion_field_walk"
    assert select_route(dandelion, cannon_enabled=False).id == "dandelion_field_walk"

    only_walk = FieldDefinition("only_walk", "Only walk", routes=(Route("w", "walk"),))
    assert select_route(only_walk, cannon_enabled=True).id == "w"
    only_cannon = FieldDefinition("only_cannon", "Only cannon", routes=(Route("c", "cannon"),))
    assert select_route(only_cannon, cannon_enabled=True).id == "c"
    with pytest.raises(RouteUnavailableError, match="no walking route"):
        select_route(only_cannon, cannon_enabled=False)
    neither = FieldDefinition("empty", "Empty")
    for enabled in (False, True):
        with pytest.raises(RouteUnavailableError, match="neither"):
            select_route(neither, cannon_enabled=enabled)


def test_route_navigator_executes_steps_incrementally_without_blocking() -> None:
    controller = SimulatedController()
    navigator = RouteNavigator(controller, _walk_route())
    navigator.start(0.0)

    progress = navigator.tick(0.0)
    assert not progress.arrived and progress.steps_completed == 0
    assert controller.held_keys == {"w"}
    assert [a.kind for a in controller.actions] == ["key_down"]

    # Within hold duration no new commands are emitted.
    progress = navigator.tick(0.25)
    assert not progress.arrived
    assert [a.kind for a in controller.actions] == ["key_down"]

    # At 0.5s hold finishes, key is released, and the 200ms wait step starts.
    progress = navigator.tick(0.5)
    assert not progress.arrived
    assert controller.held_keys == set()
    assert [a.kind for a in controller.actions] == ["key_down", "key_up"]
    assert progress.steps_completed == 1

    progress = navigator.tick(0.65)
    assert not progress.arrived
    assert [a.kind for a in controller.actions] == ["key_down", "key_up"]

    # At 0.7s the wait ends; instant tap and click steps execute in order.
    progress = navigator.tick(0.7)
    assert progress.arrived and not progress.landmark_confirmed
    assert progress.steps_completed == 4 and progress.total_steps == 4
    assert [a.kind for a in controller.actions] == ["key_down", "key_up", "tap_key", "click"]
    assert controller.actions[-2].key == "space"
    assert controller.actions[-1].button == "right"
    # Finished navigator keeps reporting arrived and sends no more commands.
    again = navigator.tick(5.0)
    assert again.arrived and len(controller.actions) == 4


def test_empty_route_arrives_immediately() -> None:
    navigator = RouteNavigator(SimulatedController(), Route("empty", "walk", steps=()))
    navigator.start(3.0)
    progress = navigator.tick(3.0)
    assert progress.arrived and progress.steps_completed == 0


def test_navigator_requires_start_before_tick() -> None:
    navigator = RouteNavigator(SimulatedController(), _walk_route())
    with pytest.raises(RuntimeError, match="start"):
        navigator.tick(0.0)


def test_landmark_arrival_stops_route_early_and_releases_hold_key() -> None:
    route = Route(
        "landmark_route",
        "walk",
        steps=(RouteStep("hold", "w", 1000), RouteStep("tap", "space")),
        arrival_landmark="field_gate",
        arrival_timeout_ms=5000,
    )
    controller = SimulatedController()
    navigator = RouteNavigator(controller, route)
    navigator.start(0.0)
    assert not navigator.tick(0.0).arrived
    assert controller.held_keys == {"w"}

    progress = navigator.tick(0.1, ["field_gate"])
    assert progress.arrived and progress.landmark_confirmed
    assert controller.held_keys == set()
    assert [a.kind for a in controller.actions] == ["key_down", "key_up"]
    # The remaining tap step is never executed.
    navigator.tick(0.2, ["field_gate"])
    assert [a.kind for a in controller.actions] == ["key_down", "key_up"]


def test_missing_landmark_raises_orientation_lost_after_timeout() -> None:
    route = Route(
        "landmark_route",
        "walk",
        steps=(RouteStep("tap", "w"),),
        arrival_landmark="field_gate",
        arrival_timeout_ms=300,
    )
    controller = SimulatedController()
    navigator = RouteNavigator(controller, route)
    navigator.start(0.0)
    progress = navigator.tick(0.0)
    assert not progress.arrived and progress.waiting_for_landmark
    assert navigator.tick(0.29).waiting_for_landmark
    with pytest.raises(OrientationLostError, match="field_gate"):
        navigator.tick(0.31)
    assert [a.kind for a in controller.actions] == ["tap_key"]


def test_route_step_timeout_raises_orientation_lost() -> None:
    route = Route(
        "slow_route",
        "walk",
        steps=(RouteStep("hold", "w", 5000),),
        arrival_timeout_ms=300,
    )
    controller = SimulatedController()
    navigator = RouteNavigator(controller, route)
    navigator.start(0.0)
    navigator.tick(0.0)
    with pytest.raises(OrientationLostError, match="slow_route"):
        navigator.tick(0.31)


def test_pause_releases_hold_key_and_resume_restarts_step_and_extends_deadline() -> None:
    route = Route(
        "pausable",
        "walk",
        steps=(RouteStep("hold", "w", 1000),),
        arrival_timeout_ms=2000,
    )
    controller = SimulatedController()
    navigator = RouteNavigator(controller, route)
    navigator.start(0.0)
    navigator.tick(0.1)
    assert controller.held_keys == {"w"}

    navigator.suspend(0.1)
    assert controller.held_keys == set()
    assert [a.kind for a in controller.actions] == ["key_down", "key_up"]
    # While suspended nothing happens even after the original timeout.
    paused_progress = navigator.tick(50.0)
    assert not paused_progress.arrived
    assert len(controller.actions) == 2

    navigator.resume(50.0)
    progress = navigator.tick(50.0)
    assert not progress.arrived
    assert controller.held_keys == {"w"}
    assert [a.kind for a in controller.actions] == ["key_down", "key_up", "key_down"]
    # Pause duration did not count against the route timeout.
    progress = navigator.tick(51.0)
    assert progress.arrived
    assert controller.held_keys == set()
    assert [a.kind for a in controller.actions] == ["key_down", "key_up", "key_down", "key_up"]


def test_abort_releases_active_key_and_suspends() -> None:
    controller = SimulatedController()
    navigator = RouteNavigator(controller, _walk_route())
    navigator.start(0.0)
    navigator.tick(0.0)
    navigator.abort()
    assert controller.held_keys == set()
    assert [a.kind for a in controller.actions] == ["key_down", "key_up"]
    assert not navigator.tick(1.0).arrived


def test_target_navigator_steps_toward_target_and_corrects_direction() -> None:
    controller = SimulatedController(initial_cursor=(0.0, 0.0))
    navigator = TargetNavigator(controller, max_step_px=100.0, tolerance_px=10.0)
    assert not navigator.step_towards(300.0, 400.0)
    assert controller.cursor_position() == pytest.approx((60.0, 80.0))
    # Target moved; next step uses the fresh target coordinates.
    assert not navigator.step_towards(250.0, 250.0)
    x, y = controller.cursor_position()
    assert x > 60.0 and y > 80.0 and x < 250.0 and y < 250.0
    for _ in range(10):
        if navigator.step_towards(250.0, 250.0):
            break
    due_x, due_y = controller.cursor_position()
    assert ((due_x - 250.0) ** 2 + (due_y - 250.0) ** 2) ** 0.5 <= 10.0 + 1e-6
    moves_before = len(controller.actions)
    assert navigator.step_towards(250.0, 250.0)
    assert len(controller.actions) == moves_before  # already in tolerance: no extra move


def test_target_navigator_stops_within_tolerance_without_extra_move() -> None:
    controller = SimulatedController(initial_cursor=(95.0, 0.0))
    navigator = TargetNavigator(controller, max_step_px=100.0, tolerance_px=10.0)
    assert navigator.step_towards(100.0, 0.0)
    assert controller.actions == []
    # Single step can land exactly on a target closer than max_step.
    controller2 = SimulatedController(initial_cursor=(0.0, 0.0))
    navigator2 = TargetNavigator(controller2, max_step_px=100.0, tolerance_px=10.0)
    assert navigator2.step_towards(30.0, 40.0)
    assert controller2.cursor_position() == pytest.approx((30.0, 40.0))


def test_target_navigator_validation() -> None:
    controller = SimulatedController()
    with pytest.raises(ValueError):
        TargetNavigator(controller, max_step_px=0)
    with pytest.raises(ValueError):
        TargetNavigator(controller, tolerance_px=0)
    navigator = TargetNavigator(controller)
    with pytest.raises(ValueError):
        navigator.step_towards(float("nan"), 10.0)


def test_clock_helper() -> None:
    clock = SimClock(5.0)
    assert clock() == 5.0 and clock.advance(0.5) == 5.5 and clock.set(1.0) == 1.0
