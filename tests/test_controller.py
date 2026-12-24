from __future__ import annotations

import threading

import pytest

from controller import ControlAction, Controller, ControllerError, SimulatedController
from controller.pynput_controller import PynputController


def test_simulated_controller_records_actions_and_held_keys() -> None:
    seen: list[ControlAction] = []
    controller = SimulatedController(initial_cursor=(10, 20), on_action=seen.append)
    assert isinstance(controller, Controller)
    assert controller.cursor_position() == (10.0, 20.0)

    controller.move_mouse_to(30, 40)
    controller.click("left")
    controller.key_down("w")
    controller.key_down("shift")
    assert controller.held_keys == {"w", "shift"}
    controller.key_up("w")
    assert controller.held_keys == {"shift"}
    controller.tap_key("space")
    controller.release_all()
    assert controller.held_keys == set()

    kinds = [action.kind for action in controller.actions]
    assert kinds == [
        "move_mouse_to",
        "click",
        "key_down",
        "key_down",
        "key_up",
        "tap_key",
        "release_all",
    ]
    assert seen == controller.actions
    assert controller.actions[1].x == 30.0 and controller.actions[1].button == "left"
    assert controller.release_all_calls == 1
    controller.clear_actions()
    assert controller.actions == []


def test_simulated_controller_failure_injection_and_validation() -> None:
    controller = SimulatedController()
    controller.fail_next("move_mouse_to")
    with pytest.raises(ControllerError, match="move_mouse_to"):
        controller.move_mouse_to(10, 10)
    assert controller.cursor_position() == (0.0, 0.0)
    assert controller.actions == []
    # Failure is one-shot.
    controller.move_mouse_to(10, 10)
    assert controller.cursor_position() == (10.0, 10.0)

    controller.fail_next("tap_key")
    with pytest.raises(ControllerError):
        controller.tap_key("w")
    controller.tap_key("w")

    with pytest.raises(ControllerError):
        controller.move_mouse_to(float("inf"), 0)
    with pytest.raises(ControllerError):
        controller.click("thumb")
    with pytest.raises(ControllerError):
        controller.key_down("")
    with pytest.raises(ControllerError):
        controller.key_up("")


class _FakeKeyNamespace:
    space = "<space-key>"
    enter = "<enter-key>"
    esc = "<esc-key>"
    f5 = "<f5-key>"
    shift = "<shift-key>"


class _FakeKeyboard:
    def __init__(self) -> None:
        self.pressed: list = []
        self.released: list = []
        self.fail_press: set = set()
        self.fail_release: set = set()

    def press(self, key) -> None:
        if key in self.fail_press:
            raise RuntimeError("press failed")
        self.pressed.append(key)

    def release(self, key) -> None:
        if key in self.fail_release:
            raise RuntimeError("release failed")
        self.released.append(key)


class _FakeButtonNamespace:
    left = "BTN_LEFT"
    right = "BTN_RIGHT"
    middle = "BTN_MIDDLE"


class _FakeMouse:
    def __init__(self) -> None:
        self.position = (5, 6)
        self.clicked: list = []

    def click(self, button) -> None:
        self.clicked.append(button)


def _fake_pynput_controller() -> tuple[PynputController, _FakeKeyboard, _FakeMouse]:
    controller = object.__new__(PynputController)
    controller._lock = threading.RLock()
    controller._held = set()
    controller._keyboard_module = type("KM", (), {"Key": _FakeKeyNamespace})()
    controller._mouse_module = type("MM", (), {"Button": _FakeButtonNamespace})()
    controller._keyboard = _FakeKeyboard()
    controller._mouse = _FakeMouse()
    return controller, controller._keyboard, controller._mouse


def test_pynput_key_and_button_mapping_without_real_input() -> None:
    controller, keyboard, mouse = _fake_pynput_controller()
    controller.key_down("space")
    controller.key_down("A")
    controller.key_up("space")
    controller.tap_key("f5")
    assert keyboard.pressed == ["<space-key>", "A", "<f5-key>"]
    assert keyboard.released == ["<space-key>", "<f5-key>"]
    assert controller._held == {"A"}

    controller.move_mouse_to(100.6, 200.2)
    assert mouse.position == (101, 200)
    assert controller.cursor_position() == (101.0, 200.0)
    controller.click("right")
    assert mouse.clicked == ["BTN_RIGHT"]

    with pytest.raises(ControllerError, match="unsupported key"):
        controller.key_down("not-a-key")
    with pytest.raises(ControllerError, match="unsupported mouse button"):
        controller.click("extra")
    with pytest.raises(ControllerError):
        controller.move_mouse_to(float("nan"), 1.0)


def test_pynput_release_all_releases_remaining_keys_even_after_error() -> None:
    controller, keyboard, _ = _fake_pynput_controller()
    controller.key_down("w")
    controller.key_down("space")
    controller.key_down("enter")
    assert controller._held == {"w", "space", "enter"}
    keyboard.fail_release.add("<space-key>")
    with pytest.raises(ControllerError, match="failed to release"):
        controller.release_all()
    # The failing key did not prevent the others from being released.
    assert "<enter-key>" in keyboard.released
    assert controller._held == set()
    # Second call is a safe no-op.
    controller.release_all()


def test_pynput_tap_and_press_errors_are_wrapped() -> None:
    controller, keyboard, _ = _fake_pynput_controller()
    keyboard.fail_press.add("x")
    with pytest.raises(ControllerError, match="cannot press"):
        controller.tap_key("x")
    assert "x" not in controller._held

    keyboard.fail_release.add("y")
    with pytest.raises(ControllerError, match="cannot release"):
        controller.tap_key("y")
    # Cleanup release was attempted twice in total.
    with pytest.raises(ControllerError):
        controller.key_up("y")
