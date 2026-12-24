from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

from capture import CallableCapture, Frame
from config import Catalog, Route, RouteStep
from controller import SimulatedController
from engine import Engine, EngineRunner, LiveVisionSession, SessionState
from engine.events import EventKind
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


def pump_until(qapp, predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


def make_factory(
    catalog: Catalog,
    tmp_path: Path,
    *,
    observation=None,
    priorities: dict | None = None,
    long_route: bool = False,
    unavailable: bool = False,
):
    """Build a fast deterministic runtime factory for GUI tests."""
    if long_route:
        field = simple_field(
            "test_field",
            routes=(
                Route(
                    "test_hold",
                    "walk",
                    steps=(RouteStep("hold", "w", 10000),),
                    arrival_timeout_ms=30000,
                ),
            ),
        )
    else:
        field = simple_field("test_field", routes=(Route("test_instant", "walk", steps=()),))
    small = catalog_with_fields(catalog, [field], token_ids=TOKEN_IDS)
    profile = profile_for(small, field_id="test_field", priorities=priorities)
    state = {
        "factory_calls": [],
        "bundles": [],
        "controllers": [],
        "options": [],
        "small": small,
        "profile": profile,
    }

    def factory(options: RuntimeOptions, run_profile):
        state["options"].append(options)
        controller = SimulatedController(initial_cursor=(320.0, 180.0))
        if observation is not None and not unavailable:
            detector = ScriptedDetector([[observation]])
        else:
            detector = ScriptedDetector([[]])
        journal = EventJournal(None)
        engine = Engine(
            catalog=small,
            capture=CallableCapture(lambda: make_frame(timestamp=time.monotonic())),
            controller=controller,
            detector=detector,
            focus_monitor=MutableFocusMonitor(True),
            journal=journal,
            clock=time.monotonic,
        )
        runner = EngineRunner(engine, tick_interval_s=0.005)
        bundle = RuntimeBundle(engine=engine, runner=runner, journal=journal, options=options, world=None)
        state["bundles"].append(bundle)
        state["controllers"].append(controller)
        state["factory_calls"].append((options, run_profile))
        return bundle

    return small, profile, factory, state


def test_gui_profile_save_load_and_profile_combo(qapp, catalog: Catalog, tmp_path: Path) -> None:
    from ui.main_window import MainWindow

    small, profile, factory, state = make_factory(catalog, tmp_path)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        assert window.mode_combo.currentData() == "simulate"
        assert window.field_combo.currentData() == "test_field"
        assert window.token_table.rowCount() == len(TOKEN_IDS)
        assert window.start_button.isEnabled()
        assert not window.pause_button.isEnabled()
        assert not window.resume_button.isEnabled()
        assert not window.stop_button.isEnabled()
        assert not window.emergency_button.isEnabled()
        assert window.profile_combo.currentText() == "default"
        info = window.templates_info_label.text()
        assert "Шаблоны из assets/" in info and "3" in info and "полей: 1" in info
        assert window._save_profile_to(tmp_path / "profiles" / "default.json") is True

        window.cannon_check.setChecked(True)
        window._enabled_checks["focus"].setChecked(False)
        window._priority_spins["focus"].setValue(7)
        window._priority_spins["red_bomb"].setValue(100)
        window.threshold_spin.setValue(0.87)
        save_path = tmp_path / "profiles" / "custom.json"
        assert window._save_profile_to(save_path) is True
        assert save_path.is_file()
        raw = json.loads(save_path.read_text(encoding="utf-8"))
        assert raw["name"] == "custom" and raw["cannon_enabled"] is True
        assert raw["detection"]["confidence_threshold"] == pytest.approx(0.87)
        by_id = {item["token_type"]: item for item in raw["tokens"]}
        assert by_id["focus"]["enabled"] is False and by_id["focus"]["priority"] == 7
        assert by_id["red_bomb"]["priority"] == 100
        assert "custom" in [window.profile_combo.itemText(i) for i in range(window.profile_combo.count())]

        # Mutate widgets, then load the saved profile.
        window.cannon_check.setChecked(False)
        window._enabled_checks["focus"].setChecked(True)
        window._priority_spins["red_bomb"].setValue(1)
        window.threshold_spin.setValue(0.95)
        assert window._load_profile_from(save_path) is True
        assert window.cannon_check.isChecked() is True
        assert window._enabled_checks["focus"].isChecked() is False
        assert window._priority_spins["red_bomb"].value() == 100
        assert window.threshold_spin.value() == pytest.approx(0.87)
        assert window._base_profile.name == "custom"

        # Save a second profile via the button path and select it from the combo.
        window.profile_combo.setCurrentText("default")
        window.threshold_spin.setValue(0.91)
        window._priority_spins["focus"].setValue(55)
        window.profile_combo.setCurrentText("second")
        assert window._save_profile_to(tmp_path / "profiles" / "second.json") is True
        window.profile_combo.setCurrentText("default")
        qapp.processEvents()
        assert window.threshold_spin.value() == pytest.approx(0.90)
        window.profile_combo.setCurrentText("second")
        qapp.processEvents()
        assert window.threshold_spin.value() == pytest.approx(0.91)
        assert window._priority_spins["focus"].value() == 55
        assert "Профиль загружен" in window.journal_view.toPlainText()
    finally:
        window.close()


def test_gui_control_flow_preview_journal_and_emergency_stop(qapp, catalog: Catalog, tmp_path: Path) -> None:
    from ui.main_window import MainWindow

    observation = make_observation("focus", 320, 180, confidence=0.96)
    small, profile, factory, state = make_factory(catalog, tmp_path, observation=observation)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        window.show()
        qapp.processEvents()
        assert "Simulation" in window.mode_info_label.text()
        assert "Ожидание (IDLE)" in window.status_label.text()
        assert window.start_button.isEnabled() and not window.pause_button.isEnabled()

        window.start_button.click()
        assert pump_until(
            qapp,
            lambda: window.engine is not None
            and window.engine.state in (SessionState.FARMING, SessionState.TARGETING, SessionState.COLLECTING),
        )
        assert pump_until(
            qapp,
            lambda: window.objects_list.count() >= 1
            and window.preview_label.pixmap() is not None
            and not window.preview_label.pixmap().isNull(),
        )
        qapp.processEvents()
        assert "focus" in window.objects_list.item(0).text()
        assert "conf=0.96" in window.objects_list.item(0).text()
        assert window.objects_count_label.text() == "Найдено: 1"
        assert not window.start_button.isEnabled()
        assert not window.field_combo.isEnabled()
        assert not window.mode_combo.isEnabled()
        assert window.pause_button.isEnabled() or window.engine.state == SessionState.COLLECTING
        assert window.emergency_button.isEnabled()
        text = window.journal_view.toPlainText()
        assert "state_changed" in text and "targets_observed" in text
        assert "Захват: активен" in window.capture_state_label.text()
        assert "Backend: работает" in window.backend_state_label.text()
        assert "Simulation" in window.mode_info_label.text()
        assert "test_field" in window.field_info_label.text() or "Test Field" in window.field_info_label.text()
        assert window.target_info_label.text() != "Текущая цель: —" or window.engine.target is None

        assert pump_until(
            qapp,
            lambda: window.engine.state == SessionState.FARMING
            and window.pause_button.isEnabled()
            and "(FARMING)" in window.status_label.text(),
        )
        window.pause_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.PAUSED)
        assert pump_until(qapp, lambda: "Пауза (PAUSED)" in window.status_label.text())
        assert window.resume_button.isEnabled() and not window.pause_button.isEnabled()
        assert not window.start_button.isEnabled() and not window.field_combo.isEnabled()
        assert window.stop_button.isEnabled() and window.emergency_button.isEnabled()
        assert "Захват: пауза" in window.capture_state_label.text()

        window.resume_button.click()
        assert pump_until(
            qapp,
            lambda: window.engine.state in (SessionState.FARMING, SessionState.TARGETING, SessionState.COLLECTING, SessionState.VERIFYING),
        )
        qapp.processEvents()
        assert not window.resume_button.isEnabled()

        assert pump_until(qapp, lambda: window.stop_button.isEnabled())
        window.stop_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.STOPPED)
        assert pump_until(qapp, lambda: "Остановлено (STOPPED)" in window.status_label.text())
        assert window.start_button.isEnabled() and window.field_combo.isEnabled()
        assert window.mode_combo.isEnabled()
        assert not window.pause_button.isEnabled() and not window.resume_button.isEnabled()
        assert not window.stop_button.isEnabled() and not window.emergency_button.isEnabled()

        # Second session: emergency stop button must stop the engine.
        window.start_button.click()
        assert pump_until(
            qapp,
            lambda: window.engine is not None
            and window.engine.state in (SessionState.FARMING, SessionState.TARGETING)
            and window.emergency_button.isEnabled(),
        )
        window.emergency_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.STOPPED)
        qapp.processEvents()
        assert "аварийная остановка" in window.journal_view.toPlainText()
        assert window.engine.stats.snapshot()["emergency_stops"] == 1
        assert window.start_button.isEnabled()
    finally:
        window.close()
    assert all(not bundle.runner.is_worker_alive for bundle in state["bundles"])
    assert all(controller.held_keys == set() for controller in state["controllers"])


def test_gui_mode_validation_and_options(qapp, catalog: Catalog, tmp_path: Path, monkeypatch) -> None:
    from ui.main_window import MainWindow

    small, profile, factory, state = make_factory(catalog, tmp_path)
    warnings: list[tuple] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: warnings.append(args) or QMessageBox.StandardButton.Ok)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        # Replay requires a frames directory.
        replay_index = window.mode_combo.findData("replay")
        window.mode_combo.setCurrentIndex(replay_index)
        qapp.processEvents()
        assert window.frames_edit.isEnabled() is True
        assert not window.window_combo.isEnabled()
        window.frames_edit.setText("")
        window.start_button.click()
        assert warnings and "Replay" in warnings[-1][2]
        assert window.engine is None and not state["factory_calls"]
        window.frames_edit.setText(str(tmp_path / "frames"))
        window.start_button.click()
        assert pump_until(qapp, lambda: len(state["factory_calls"]) == 1)
        opts, run_profile = state["factory_calls"][-1]
        assert opts.mode == "replay" and opts.frames_dir == str(tmp_path / "frames")
        assert opts.allow_real_input is False and opts.journal_path is not None
        assert run_profile.confidence_threshold == pytest.approx(0.90)
        assert pump_until(qapp, lambda: window.engine is not None and window.stop_button.isEnabled())
        window.stop_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.STOPPED)

        # Real mode is blocked until consent is explicitly checked and title exists.
        window.mode_combo.setCurrentIndex(window.mode_combo.findData("real"))
        qapp.processEvents()
        assert window.real_consent_check.isEnabled() and not window.real_consent_check.isChecked()
        window.real_consent_check.setChecked(False)
        window.start_button.click()
        assert "Real" in warnings[-1][2] and len(state["factory_calls"]) == 1
        window.real_consent_check.setChecked(True)
        window.window_combo.setCurrentText("Roblox")
        window.region_edit.setText("10,20,640,360")
        window.start_button.click()
        assert pump_until(qapp, lambda: len(state["factory_calls"]) == 2)
        opts = state["factory_calls"][-1][0]
        assert opts.mode == "real" and opts.allow_real_input is True
        assert opts.window_title == "Roblox" and opts.region == (10, 20, 640, 360)
        assert opts.focus_grace_s == pytest.approx(5.0)
        assert pump_until(qapp, lambda: window.engine is not None and window.stop_button.isEnabled())
        window.emergency_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.STOPPED and window.start_button.isEnabled())

        # Invalid region is reported without starting a session.
        window.region_edit.setText("bad region")
        count_before = len(state["factory_calls"])
        window.start_button.click()
        assert len(state["factory_calls"]) == count_before
        assert "Область" in warnings[-1][2]
    finally:
        window.close()


def test_gui_live_vision_shows_tokens_and_proposed_target_without_input(qapp, catalog: Catalog, tmp_path: Path) -> None:
    from ui.main_window import MainWindow

    observations = [
        make_observation("focus", 200, 160, confidence=0.94),
        make_observation("red_bomb", 420, 180, confidence=0.92),
    ]
    small, profile, runtime_factory, state = make_factory(
        catalog, tmp_path, priorities={"focus": (True, 50), "red_bomb": (True, 90), "blue_bomb": (True, 10)}
    )
    created_sessions: list[LiveVisionSession] = []
    created_options: list[RuntimeOptions] = []

    def live_factory(prof, opts, on_snapshot, on_error):
        created_options.append(opts)
        session = LiveVisionSession(
            catalog=small,
            profile=prof,
            capture=ScriptedCapture(lambda: make_frame(timestamp=time.monotonic())),
            detector=ScriptedDetector([observations]),
            frame_interval_s=0.01,
            on_snapshot=on_snapshot,
            on_error=on_error,
        )
        created_sessions.append(session)
        return session

    window = MainWindow(
        small,
        tmp_path / "profiles",
        runtime_factory,
        initial_profile=profile,
        initial_mode="live_vision",
        live_vision_factory=live_factory,
    )
    try:
        assert window.mode_combo.currentData() == "live_vision"
        assert window.window_combo.isEnabled() and window.region_edit.isEnabled()
        assert not window.frames_edit.isEnabled()
        assert not window.real_consent_check.isEnabled()
        assert "Live Vision" in window.mode_hint_label.text()
        window.region_edit.setText("0,0,640,360")
        window.show()
        qapp.processEvents()
        window.start_button.click()
        assert pump_until(
            qapp,
            lambda: window.objects_list.count() >= 2
            and window.preview_label.pixmap() is not None
            and not window.preview_label.pixmap().isNull(),
        )
        qapp.processEvents()
        assert len(created_sessions) == 1
        assert created_options[-1].mode == "live_vision"
        assert created_options[-1].region == (0, 0, 640, 360)
        assert not state["factory_calls"]  # no Engine/Controller was created
        assert window.engine is None and window.runner is None
        assert not hasattr(created_sessions[0], "controller")
        assert window.objects_list.count() == 2
        target_rows = [window.objects_list.item(i).text() for i in range(window.objects_list.count())]
        assert any(row.startswith("→ ЦЕЛЬ") and "red_bomb" in row for row in target_rows)
        assert "red_bomb" in window.target_info_label.text() and "90" in window.target_info_label.text()
        assert "НЕ отправляется" in window.stats_label.text()
        assert "Live Vision" in window.status_label.text()
        assert "Захват: активен" in window.capture_state_label.text()
        assert not window.start_button.isEnabled() and window.stop_button.isEnabled()
        assert not window.pause_button.isEnabled() and not window.resume_button.isEnabled()
        journal = window.journal_view.toPlainText()
        assert "Live Vision запущен" in journal and "Команды управления не отправляются" in journal
        assert "Live Vision #" in journal

        window.stop_button.click()
        qapp.processEvents()
        assert "Live Vision: остановлено" in window.status_label.text()
        assert window.start_button.isEnabled()
        assert not created_sessions[0].is_running
        assert any("Live Vision остановлен" in line for line in window.journal_view.toPlainText().splitlines())
    finally:
        window.close()


def test_gui_live_vision_capture_error_is_reported(qapp, catalog: Catalog, tmp_path: Path) -> None:
    from ui.main_window import MainWindow

    small, profile, runtime_factory, _state = make_factory(catalog, tmp_path)

    def live_factory(prof, opts, on_snapshot, on_error):
        return LiveVisionSession(
            catalog=small,
            profile=prof,
            capture=ScriptedCapture(lambda: make_frame(), available=False),
            detector=ScriptedDetector([[]]),
            frame_interval_s=0.01,
            on_snapshot=on_snapshot,
            on_error=on_error,
        )

    window = MainWindow(
        small,
        tmp_path / "profiles",
        runtime_factory,
        initial_profile=profile,
        initial_mode="live_vision",
        live_vision_factory=live_factory,
    )
    try:
        window.start_button.click()
        assert pump_until(qapp, lambda: "Live Vision: ошибка" in window.status_label.text())
        qapp.processEvents()
        assert "Захват: ошибка" in window.capture_state_label.text()
        assert "ОШИБКА Live Vision" in window.journal_view.toPlainText()
        assert window.start_button.isEnabled()
        assert not window.stop_button.isEnabled()
    finally:
        window.close()


def test_gui_close_while_running_stops_session(qapp, catalog: Catalog, tmp_path: Path) -> None:
    from ui.main_window import MainWindow

    small, profile, factory, state = make_factory(catalog, tmp_path, long_route=True)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        window.start_button.click()
        assert pump_until(
            qapp,
            lambda: window.engine is not None
            and window.engine.state == SessionState.NAVIGATING
            and state["controllers"]
            and state["controllers"][-1].held_keys == {"w"},
        )
        engine = window.engine
        runner = window.runner
        controller = state["controllers"][-1]
        window.close()
        qapp.processEvents()
        assert not runner.is_worker_alive
        assert engine.state == SessionState.STOPPED
        assert controller.held_keys == set()
    finally:
        window.shutdown()


def test_gui_mode_change_while_stopped_resets_display(qapp, catalog: Catalog, tmp_path: Path) -> None:
    from ui.main_window import MainWindow

    small, profile, factory, _state = make_factory(catalog, tmp_path)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        window.mode_combo.setCurrentIndex(window.mode_combo.findData("live_vision"))
        qapp.processEvents()
        assert "Live Vision" in window.mode_info_label.text()
        assert "Live Vision: остановлено" in window.status_label.text()
        assert "НЕ отправляются" in window.mode_hint_label.text()
        window.mode_combo.setCurrentIndex(window.mode_combo.findData("simulate"))
        qapp.processEvents()
        assert "Simulation" in window.mode_info_label.text()
        assert "Ожидание (IDLE)" in window.status_label.text()
        assert window.start_button.isEnabled()
    finally:
        window.close()


def test_first_run_dialog_reports_resources_dependencies_and_simulation(qapp, catalog: Catalog) -> None:
    from config.diagnostics import build_environment_report
    from ui.first_run import FirstRunDialog

    dialog = FirstRunDialog(build_environment_report(catalog))
    try:
        text = dialog.report_label.text()
        assert "Ресурсы" in text and "50" in text and "2" in text
        assert "Зависимости" in text and "PySide6" in text and "OpenCV" in text
        assert "Simulation" in text and "Live Vision" in text
        assert "Ограничения" in text and "не подтверждены" in text
        assert dialog.continue_button.text() == "Продолжить в Simulation"
        dialog.continue_button.click()
        assert dialog.result() == dialog.DialogCode.Accepted
    finally:
        dialog.close()
