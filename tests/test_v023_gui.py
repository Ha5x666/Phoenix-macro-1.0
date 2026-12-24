from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

from engine.events import EngineEvent, EventKind
from engine.states import SessionState
from tests.test_gui import make_factory, pump_until


def test_gui_calibration_apply_roi_save_and_movement_test_controls(qapp, catalog, tmp_path: Path, monkeypatch) -> None:
    from ui.main_window import MainWindow

    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "data"))
    logs_dir = tmp_path / "logs"
    monkeypatch.setenv("PHOENIX_LOGS_DIR", str(logs_dir))
    warnings: list[tuple] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: warnings.append(args) or QMessageBox.StandardButton.Ok)
    small, profile, factory, state = make_factory(catalog, tmp_path)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        assert window.calibration_group.title() == "Тесты и калибровка"
        assert window.apply_calibration_button.text() == "Применить калибровку"
        assert window.movement_test_button.text() == "Тест перемещения"
        assert window.single_collect_button.text() == "Тест сбора одного токена"
        assert window.gather_field_button.text() == "Сбор на текущем поле"
        assert window.camera_calibration_button.text() == "Калибровка камеры"
        assert window.route_calibration_button.text() == "Калибровка маршрута"
        assert "не задана" in window.calibration_status_label.text()
        assert "Персонаж: не задана" in window.movement_status_label.text()

        # Movement test refuses while uncalibrated and explains the reason.
        window.movement_test_button.click()
        qapp.processEvents()
        assert "сначала примените калибровку" in window.journal_view.toPlainText()
        assert window._controller_diagnostics is None

        # Invalid calibration is rejected.
        window.player_anchor_edit.setText("1.5,0.5")
        window._apply_calibration_clicked()
        qapp.processEvents()
        assert window._base_profile.movement.calibrated is False
        assert warnings and "Позиция персонажа" in warnings[-1][2]

        # Valid anchor + ROI calibration are applied and persisted in the profile.
        window.player_anchor_edit.setText("0.50,0.62")
        window.roi_edit.setText("0.05,0.15,0.9,0.75")
        window.apply_calibration_button.click()
        qapp.processEvents()
        assert window._base_profile.movement.calibrated is True
        assert window._base_profile.movement.player_anchor == pytest.approx((0.50, 0.62))
        assert window._base_profile.detection_roi == pytest.approx((0.05, 0.15, 0.9, 0.75))
        assert "разрешено" in window.calibration_status_label.text()
        assert "Калибровка сохранена" in window.journal_view.toPlainText()

        target = tmp_path / "profiles" / "calibrated.json"
        assert window._save_profile_to(target) is True
        raw = json.loads(target.read_text(encoding="utf-8"))
        assert raw["movement"]["calibrated"] is True
        assert raw["movement"]["player_anchor"] == pytest.approx([0.50, 0.62])
        assert raw["detection"]["roi"] == pytest.approx([0.05, 0.15, 0.9, 0.75])
        assert raw["detection"]["tracking"] is True
        assert raw["collection"]["mechanic"] == "pointer_click"

        # Movement test sends only a trial command and never claims confirmed movement.
        window.movement_test_button.click()
        qapp.processEvents()
        assert window._controller_diagnostics is not None
        assert pump_until(qapp, lambda: not window._controller_diagnostics.is_active, timeout=2.0)
        assert window._diag_controller.held_keys == set()
        assert "НЕ подтверждено" in window.movement_status_label.text()
        assert "Тест перемещения" in window.journal_view.toPlainText()

        # Camera calibration button uses the diagnostics controller and logs instructions.
        window.camera_calibration_button.click()
        qapp.processEvents()
        assert "Калибровка камеры" in window.journal_view.toPlainText()
        assert any(a.kind == "tap_key" and a.key == "left" for a in window._diag_controller.actions)

        # Route calibration writes a report without invented coordinates.
        window.route_calibration_button.click()
        qapp.processEvents()
        reports = sorted((logs_dir / "diagnostics").glob("route_calibration_*.json"))
        assert reports
        payload = json.loads(reports[-1].read_text(encoding="utf-8"))
        assert payload["summary"]["routes"] == 1
        assert payload["required_materials"]
        assert "Калибровка маршрута" in window.journal_view.toPlainText()

        # Gathering/test buttons start a test session with start_at_field/single_target options.
        window.gather_field_button.click()
        assert pump_until(qapp, lambda: len(state["factory_calls"]) == 1)
        opts = state["factory_calls"][-1][0]
        assert opts.start_at_field is True and opts.single_target is False
        assert pump_until(qapp, lambda: window.engine is not None and window.engine.state in (SessionState.FARMING, SessionState.TARGETING))
        window.stop_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.STOPPED)
        qapp.processEvents()
        assert pump_until(qapp, lambda: window.start_button.isEnabled())

        window.single_collect_button.click()
        assert pump_until(qapp, lambda: len(state["factory_calls"]) == 2)
        opts = state["factory_calls"][-1][0]
        assert opts.start_at_field is True and opts.single_target is True
        assert "Запуск теста одного токена" in window.journal_view.toPlainText()
        assert pump_until(qapp, lambda: window.engine is not None and window.engine.state in (SessionState.FARMING, SessionState.TARGETING))
        window.stop_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.STOPPED)

        # Movement/controller event status rendering (Russian).
        window._handle_movement_event(
            EngineEvent(
                EventKind.MOVEMENT_COMMAND,
                "",
                {
                    "target": {"token_type": "focus"},
                    "keys": ["w"],
                    "movement": {"player_x": 320.0, "player_y": 252.0, "keys": ["w"]},
                },
            )
        )
        status = window.movement_status_label.text()
        assert "Персонаж: (320,252)" in status and "Концентрация" in status
        assert "Команда:" in status and "перемещение не подтверждено" in status
        window._handle_movement_event(
            EngineEvent(EventKind.FAULT, "x", {"fault": "movement_stuck"})
        )
        assert "нет подтверждённого прогресса" in window.movement_status_label.text()

        # English localization of new controls.
        window.language_combo.setCurrentIndex(window.language_combo.findData("en_US"))
        qapp.processEvents()
        assert window.calibration_group.title() == "Tests and calibration"
        assert window.apply_calibration_button.text() == "Apply calibration"
        assert window.movement_test_button.text() == "Test movement"
        assert window.single_collect_button.text() == "Single-token collection test"
        assert window.gather_field_button.text() == "Gather on current field"
        assert window.camera_calibration_button.text() == "Calibrate camera"
        assert window.route_calibration_button.text() == "Calibrate route"
        assert "Player:" in window.movement_status_label.text()
        assert "no confirmed progress" in window.movement_status_label.text()
    finally:
        window.close()


def test_gui_single_collect_button_is_rejected_in_live_vision(qapp, catalog, tmp_path: Path, monkeypatch) -> None:
    from ui.main_window import MainWindow

    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PHOENIX_LOGS_DIR", str(tmp_path / "logs"))
    small, profile, factory, _state = make_factory(catalog, tmp_path)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="live_vision")
    try:
        window.single_collect_button.click()
        qapp.processEvents()
        assert "недоступен в Live Vision" in window.journal_view.toPlainText()
        assert _state["factory_calls"] == []
    finally:
        window.close()
