from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

from controller import SimulatedController
from engine.live_vision import LiveVisionSession
from i18n import Translator
from tests.helpers import (
    ScriptedCapture,
    ScriptedDetector,
    make_frame,
    make_observation,
)
from tests.test_gui import make_factory, pump_until


def test_gui_real_readiness_label_blocks_and_becomes_ready(qapp, catalog, tmp_path: Path, monkeypatch) -> None:
    from ui.main_window import MainWindow

    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "data"))
    warnings: list[tuple] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: warnings.append(args) or QMessageBox.StandardButton.Ok)
    small, profile, factory, _state = make_factory(catalog, tmp_path)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        window.mode_combo.setCurrentIndex(window.mode_combo.findData("real"))
        qapp.processEvents()
        window.tabs.setCurrentWidget(window.farm_tab)
        qapp.processEvents()
        assert window.real_readiness_label.isVisibleTo(window)
        assert window.real_check_button.isVisibleTo(window)
        text = window.real_readiness_label.text()
        assert "Реальное управление: запуск заблокирован" in text
        assert "Реальное управление выключено по умолчанию" in text
        assert "✖" in text

        window.real_check_button.click()
        qapp.processEvents()
        journal = window.journal_view.toPlainText()
        assert "Реальное управление: запуск заблокирован" in journal

        window.real_consent_check.setChecked(True)
        qapp.processEvents()
        text = window.real_readiness_label.text()
        assert "Реальное управление: проверка пройдена" in text
        assert "Подтверждение правил: да" in text
        assert "Маршрут: test_instant" in text
        assert "Реальное управление" not in [item for item in warnings] if warnings else True

        window.region_edit.setText("bad region")
        qapp.processEvents()
        text = window.real_readiness_label.text()
        assert "Реальное управление: запуск заблокирован" in text
        assert "Захват экрана недоступен" in text and "Область" in text

        # Start is blocked with concrete reasons when region is invalid.
        window.start_button.click()
        assert warnings
        assert "Реальное управление не запущено" in warnings[-1][2]
        assert "Захват экрана" in warnings[-1][2]
        assert window.engine is None

        window.region_edit.setText("0,0,640,360")
        window.real_consent_check.setChecked(False)
        window.start_button.click()
        assert warnings
        assert "Реальное управление" in warnings[-1][2]
        assert window.engine is None

        # English localization of all new real-mode readiness controls.
        window.language_combo.setCurrentIndex(window.language_combo.findData("en_US"))
        qapp.processEvents()
        assert window.real_check_button.text() == "Check readiness"
        assert window.controller_diag_group.title() == "Controller diagnostics (without full cycle)"
        assert window.diag_forward_button.text() == "Forward (W)"
        assert window.diag_release_button.text() == "Release keys"
        assert window.save_frame_button.text() == "Save frame"
        assert window.copy_journal_button.text() == "Copy journal"
        assert window.clear_journal_button.text() == "Clear journal"
        assert window.export_diagnostics_button.text() == "Export diagnostics"
        readiness = window.real_readiness_label.text()
        assert "Real control: launch blocked" in readiness
        assert "Real control is disabled by default" in readiness
    finally:
        window.close()


def test_gui_controller_diagnostics_buttons_simulate_without_claiming_movement(qapp, catalog, tmp_path: Path, monkeypatch) -> None:
    from ui.main_window import MainWindow

    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "data"))
    small, profile, factory, _state = make_factory(catalog, tmp_path)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        assert window.controller_diag_group.title() == "Диагностика контроллера (без полного цикла)"
        assert window.diag_forward_button.text() == "Вперёд (W)"
        window.diag_forward_button.click()
        qapp.processEvents()
        assert window._controller_diagnostics is not None
        assert isinstance(window._diag_controller, SimulatedController)
        assert window._controller_diagnostics.active_key == "w"
        label = window.controller_diag_label.text()
        assert "вперёд" in label and "команда отправлена" in label and "НЕ подтверждено" in label
        assert pump_until(qapp, lambda: not window._controller_diagnostics.is_active, timeout=2.0)
        assert window._diag_controller.held_keys == set()
        kinds = [(a.kind, a.key) for a in window._diag_controller.actions if a.key]
        assert kinds == [("key_down", "w"), ("key_up", "w")]
        assert "команда отправлена" in window.controller_diag_label.text()

        window.diag_sequence_button.click()
        qapp.processEvents()
        assert pump_until(qapp, lambda: not window._controller_diagnostics.is_active, timeout=3.0)
        assert window._diag_controller.held_keys == set()
        all_actions = window._controller_diagnostics.results
        completed = [item.action for item in all_actions if item.phase == "completed"]
        assert completed[-4:] == ["forward", "back", "left", "right"]
        assert all(item.movement_verified is False for item in all_actions)
        journal = window.journal_view.toPlainText()
        assert "НЕ подтверждено" in journal and "вперёд" in journal and "назад" in journal

        window.diag_release_button.click()
        qapp.processEvents()
        assert "остановлено, клавиши отпущены" in window.controller_diag_label.text()
        assert window._diag_controller.held_keys == set()

        window.language_combo.setCurrentIndex(window.language_combo.findData("en_US"))
        qapp.processEvents()
        window.diag_camera_left_button.click()
        qapp.processEvents()
        label = window.controller_diag_label.text()
        assert "Diagnostics [simulation" in label and "camera left" in label
        assert "movement NOT verified" in label

        # Emergency stop releases diagnostic controller inputs too.
        window.diag_forward_button.click()
        qapp.processEvents()
        window.emergency_button.click()
        qapp.processEvents()
        assert window._controller_diagnostics is None
        assert window._diag_controller is None
    finally:
        window.close()


def test_gui_live_diagnostics_frame_recording_metrics_journal_and_export(
    qapp, catalog, tmp_path: Path, monkeypatch
) -> None:
    from ui.main_window import MainWindow, _GuiBridge

    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "data"))
    logs_dir = tmp_path / "logs"
    monkeypatch.setenv("PHOENIX_LOGS_DIR", str(logs_dir))
    observations = [
        make_observation("focus", 200, 160, confidence=0.94),
        make_observation("red_bomb", 420, 180, confidence=0.92),
    ]
    small, profile, _runtime_factory, _state = make_factory(
        catalog, tmp_path, priorities={"focus": (True, 50), "red_bomb": (True, 90), "blue_bomb": (True, 10)}
    )
    created: list[LiveVisionSession] = []

    def live_factory(prof, opts, on_snapshot, on_error):
        session = LiveVisionSession(
            catalog=small,
            profile=prof,
            capture=ScriptedCapture(lambda: make_frame(timestamp=time.monotonic())),
            detector=ScriptedDetector([observations]),
            frame_interval_s=0.02,
            on_snapshot=on_snapshot,
            on_error=on_error,
        )
        created.append(session)
        return session

    window = MainWindow(
        small,
        tmp_path / "profiles",
        _runtime_factory,
        initial_profile=profile,
        initial_mode="live_vision",
        live_vision_factory=live_factory,
    )
    try:
        window.region_edit.setText("0,0,640,360")
        window.show()
        qapp.processEvents()
        window.start_button.click()
        assert pump_until(qapp, lambda: window._live_snapshot is not None and window.objects_list.count() >= 2)
        assert pump_until(qapp, lambda: "FPS" in window.diag_metrics_label.text())
        metrics_text = window.diag_metrics_label.text()
        assert "Диагностика зрения" in metrics_text and "OpenCV" in metrics_text
        assert "640×360" in metrics_text and "шаблонов 3" in metrics_text and "порог 0.90" in metrics_text
        rows = "\n".join(window.objects_list.item(i).text() for i in range(window.objects_list.count()))
        assert "bbox=180,140,40,40" in rows and "масштаб=1.00" in rows

        # Save current frame (source + annotated) into logs/diagnostics.
        assert window._save_frame_clicked() is True
        diagnostics_dir = logs_dir / "diagnostics"
        saved = sorted(diagnostics_dir.glob("live_frame_*_source.png"))
        annotated = sorted(diagnostics_dir.glob("live_frame_*_annotated.png"))
        assert saved and annotated
        assert "Кадр сохранён" in window.journal_view.toPlainText()

        # Record a diagnostic session including PNG frames and the journal.
        window.save_diag_frames_check.setChecked(True)
        window.record_diag_button.click()
        qapp.processEvents()
        assert window._diag_recorder is not None
        assert window.record_diag_button.text() == "Остановить запись"
        frame_count_before = window._live_snapshot.frame_index
        assert pump_until(qapp, lambda: window._live_snapshot.frame_index >= frame_count_before + 2)
        session = created[0]
        assert window._diag_recorder in session._recorders
        window.record_diag_button.click()
        qapp.processEvents()
        assert window._diag_recorder is None
        assert window.record_diag_button.text() == "Запись диагностики"
        sessions = sorted(diagnostics_dir.glob("session_*"))
        assert sessions
        session_dir = sessions[-1]
        manifest = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
        assert manifest["settings"]["source"] == "gui" and manifest["settings"]["save_frames"] is True
        assert manifest["summary"]["frames_recorded"] >= 2
        assert set(manifest["summary"]["class_counts"]) == {"focus", "red_bomb"}
        assert (session_dir / "detections.jsonl").is_file()
        assert (session_dir / "journal.jsonl").is_file()
        assert any((session_dir / "replay_frames").glob("frame_*.png"))
        assert any((session_dir / "annotated_frames").glob("frame_*.png"))
        assert "Запись диагностической сессии начата" in window.journal_view.toPlainText()
        assert "Запись диагностической сессии остановлена" in window.journal_view.toPlainText()

        # Copy journal to clipboard.
        assert window._copy_journal_clicked() is True
        assert "Журнал скопирован" in window.journal_view.toPlainText()

        # Export diagnostics JSON.
        export_path = tmp_path / "diagnostics_export.json"
        export_result = window._export_diagnostics_to(export_path)
        assert export_result == export_path
        payload = json.loads(export_path.read_text(encoding="utf-8"))
        assert payload["kind"] == "phoenix_diagnostics_export" and payload["locale"] == "ru_RU"
        assert payload["environment"]["template_count"] == 3
        assert payload["vision"]["metrics"]["resolution"] == [640, 360]
        assert payload["vision"]["metrics"]["template_count"] == 3
        assert payload["journal_entries"]
        assert payload["extra"]["mode"] == "live_vision"
        assert "Диагностика экспортирована" in window.journal_view.toPlainText()

        # Clear journal.
        window.clear_journal_button.click()
        qapp.processEvents()
        text = window.journal_view.toPlainText()
        assert "Журнал очищен" in text and "Phoenix Macro запущен" not in text

        # English rendering of diagnostics controls after language switch.
        window.stop_button.click()
        qapp.processEvents()
        assert window._live_session is None
        window.language_combo.setCurrentIndex(window.language_combo.findData("en_US"))
        qapp.processEvents()
        assert window.save_frame_button.text() == "Save frame"
        assert window.record_diag_button.text() == "Record diagnostics"
        assert window.diag_metrics_label.text() == "Vision diagnostics: no data yet — start Live Vision or a session."
    finally:
        window.close()
    assert all(not session.is_running for session in created)
