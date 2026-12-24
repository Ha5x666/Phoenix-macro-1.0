from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest

from capture import CallableCapture, Frame
from config import Catalog, Route
from controller import SimulatedController
from engine import Engine, EngineRunner, SessionState
from engine.runtime import RuntimeBundle, RuntimeOptions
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

TOKEN_IDS = ["focus", "red_bomb", "blue_bomb"]


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    return app


def pump_until(qapp, predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


def make_bundle(catalog: Catalog, *, observation=None) -> tuple[object, RuntimeBundle, object]:
    small = catalog_with_fields(
        catalog,
        [simple_field("test_field", routes=(Route("test_instant", "walk", steps=()),))],
        token_ids=TOKEN_IDS,
    )
    profile = profile_for(small, field_id="test_field")
    controller = SimulatedController(initial_cursor=(320.0, 180.0))
    focus = MutableFocusMonitor(True)
    detector = ScriptedDetector([[observation]] if observation is not None else [[]])
    journal = EventJournal(None)
    engine = Engine(
        catalog=small,
        capture=CallableCapture(lambda: make_frame(timestamp=time.monotonic())),
        controller=controller,
        detector=detector,
        focus_monitor=focus,
        journal=journal,
        clock=time.monotonic,
    )
    runner = EngineRunner(engine, tick_interval_s=0.005)
    bundle = RuntimeBundle(
        engine=engine,
        runner=runner,
        journal=journal,
        options=RuntimeOptions(mode="simulate", journal_path=None),
        world=None,
    )
    return small, bundle, profile


def test_gui_profile_save_and_load_roundtrip(qapp, catalog: Catalog, tmp_path: Path) -> None:
    from ui.main_window import MainWindow

    small, bundle, profile = make_bundle(catalog)
    window = MainWindow(small, bundle, tmp_path / "profiles", profile)
    try:
        assert window.field_combo.currentData() == "test_field"
        assert window.token_table.rowCount() == len(TOKEN_IDS)
        assert window.start_button.isEnabled()
        assert not window.pause_button.isEnabled()
        assert not window.resume_button.isEnabled()
        assert not window.stop_button.isEnabled()
        assert not window.emergency_button.isEnabled()
        assert window.field_combo.isEnabled() and window.save_profile_button.isEnabled()

        window.cannon_check.setChecked(True)
        window._enabled_checks["focus"].setChecked(False)
        window._priority_spins["focus"].setValue(7)
        window._priority_spins["red_bomb"].setValue(100)
        save_path = tmp_path / "profiles" / "custom.json"
        assert window._save_profile_to(save_path) is True
        assert save_path.is_file()
        raw = json.loads(save_path.read_text(encoding="utf-8"))
        assert raw["name"] == "custom" and raw["cannon_enabled"] is True
        by_id = {item["token_type"]: item for item in raw["tokens"]}
        assert by_id["focus"]["enabled"] is False and by_id["focus"]["priority"] == 7
        assert by_id["red_bomb"]["priority"] == 100
        assert by_id["blue_bomb"]["enabled"] is True

        # Mutate UI, then load the saved file and verify every value is restored.
        window.cannon_check.setChecked(False)
        window._enabled_checks["focus"].setChecked(True)
        window._priority_spins["focus"].setValue(50)
        window._priority_spins["red_bomb"].setValue(1)
        assert window._load_profile_from(save_path) is True
        assert window.cannon_check.isChecked() is True
        assert window._enabled_checks["focus"].isChecked() is False
        assert window._priority_spins["focus"].value() == 7
        assert window._priority_spins["red_bomb"].value() == 100
        assert window._base_profile.name == "custom"
        loaded_from_ui = window._profile_from_ui()
        assert loaded_from_ui.to_dict() == window._base_profile.to_dict()
        assert "Профиль сохранён" in window.journal_view.toPlainText()
        assert "Профиль загружен" in window.journal_view.toPlainText()
    finally:
        window.close()


def test_gui_control_flow_preview_journal_and_emergency_stop(qapp, catalog: Catalog, tmp_path: Path) -> None:
    from ui.main_window import MainWindow

    observation = make_observation("focus", 320, 180, confidence=0.96)
    small, bundle, profile = make_bundle(catalog, observation=observation)
    window = MainWindow(small, bundle, tmp_path / "profiles", profile)
    try:
        assert "Ожидание (IDLE)" in window.status_label.text()
        window.show()
        qapp.processEvents()

        window.start_button.click()
        assert pump_until(qapp, lambda: window.engine.state in (SessionState.FARMING, SessionState.TARGETING))
        assert pump_until(
            qapp,
            lambda: window.objects_list.count() >= 1
            and window.preview_label.pixmap() is not None
            and not window.preview_label.pixmap().isNull(),
        )
        qapp.processEvents()
        assert "focus" in window.objects_list.item(0).text()
        assert not window.start_button.isEnabled()
        assert not window.field_combo.isEnabled()
        assert not window.save_profile_button.isEnabled()
        assert window.pause_button.isEnabled()
        assert window.emergency_button.isEnabled()
        assert pump_until(
            qapp,
            lambda: window.engine.state == SessionState.FARMING
            and "(FARMING)" in window.status_label.text()
            and window.pause_button.isEnabled(),
        )
        assert not window.resume_button.isEnabled()
        text = window.journal_view.toPlainText()
        assert "state_changed" in text and "targets_observed" in text
        assert window.status_label.text().startswith("Состояние:")

        # Pause and verify the GUI becomes a paused, configurable-disabled state.
        window.pause_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.PAUSED)
        qapp.processEvents()
        assert "Пауза (PAUSED)" in window.status_label.text()
        assert window.resume_button.isEnabled() and not window.pause_button.isEnabled()
        assert not window.start_button.isEnabled() and not window.field_combo.isEnabled()
        assert window.stop_button.isEnabled() and window.emergency_button.isEnabled()

        window.resume_button.click()
        assert pump_until(
            qapp,
            lambda: window.engine.state in (SessionState.FARMING, SessionState.TARGETING, SessionState.COLLECTING, SessionState.VERIFYING),
        )
        qapp.processEvents()
        assert not window.resume_button.isEnabled()
        assert window.pause_button.isEnabled()

        window.stop_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.STOPPED)
        qapp.processEvents()
        assert "Остановлено (STOPPED)" in window.status_label.text()
        assert window.start_button.isEnabled() and window.field_combo.isEnabled()
        assert window.save_profile_button.isEnabled()
        assert not window.pause_button.isEnabled() and not window.resume_button.isEnabled()
        assert not window.stop_button.isEnabled() and not window.emergency_button.isEnabled()

        # Second session: emergency stop button must stop and release inputs.
        window.start_button.click()
        assert pump_until(
            qapp,
            lambda: window.engine.state in (SessionState.FARMING, SessionState.TARGETING)
            and window.emergency_button.isEnabled(),
        )
        window.emergency_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.STOPPED)
        qapp.processEvents()
        assert "аварийная остановка" in window.journal_view.toPlainText()
        assert window.engine.stats.snapshot()["emergency_stops"] == 1
        assert window.start_button.isEnabled()
        # Stats label reflects the authoritative engine counters, not UI guesses.
        assert "Ошибок: 0" in window.stats_label.text()
    finally:
        window.close()
        qapp.processEvents()
    assert not bundle.runner.is_worker_alive
    assert bundle.engine.state == SessionState.STOPPED


def test_gui_close_while_running_stops_session(qapp, catalog: Catalog, tmp_path: Path) -> None:
    from ui.main_window import MainWindow

    # A long route keeps the engine active while the window closes.
    from config import RouteStep

    field = simple_field(
        "hold_field",
        routes=(Route("hold_route", "walk", steps=(RouteStep("hold", "w", 10000),), arrival_timeout_ms=30000),),
    )
    small = catalog_with_fields(catalog, [field], token_ids=TOKEN_IDS)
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
    runner = EngineRunner(engine, tick_interval_s=0.005)
    bundle = RuntimeBundle(engine=engine, runner=runner, journal=journal, options=RuntimeOptions(journal_path=None))
    window = MainWindow(small, bundle, tmp_path / "profiles", profile)
    try:
        window.start_button.click()
        assert pump_until(qapp, lambda: engine.state == SessionState.NAVIGATING and controller.held_keys == {"w"})
        window.close()
        qapp.processEvents()
        assert not runner.is_worker_alive
        assert engine.state == SessionState.STOPPED
        assert controller.held_keys == set()
    finally:
        window.shutdown()
        bundle.close()
