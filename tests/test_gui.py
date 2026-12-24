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
        assert window.profile_combo.currentData() == "default"
        assert window.profile_combo.currentText() == "По умолчанию"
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

        # Save a second profile via the button path and select profiles from the combo.
        window.profile_combo.setCurrentIndex(window.profile_combo.findData("default"))
        qapp.processEvents()
        window.threshold_spin.setValue(0.91)
        window._priority_spins["focus"].setValue(55)
        assert window._save_profile_to(tmp_path / "profiles" / "second.json") is True
        window.profile_combo.setCurrentIndex(window.profile_combo.findData("default"))
        qapp.processEvents()
        assert window.threshold_spin.value() == pytest.approx(0.90)
        window.profile_combo.setCurrentIndex(window.profile_combo.findData("second"))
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
        assert "Симуляция" in window.mode_info_label.text()
        assert "Ожидание" in window.status_label.text() and "Симуляция" in window.status_label.text()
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
        assert "Концентрация" in window.objects_list.item(0).text()
        assert "уверенность=0.96" in window.objects_list.item(0).text()
        assert window.objects_count_label.text() == "Найдено: 1"
        assert not window.start_button.isEnabled()
        assert not window.field_combo.isEnabled()
        assert not window.mode_combo.isEnabled()
        assert window.pause_button.isEnabled() or window.engine.state == SessionState.COLLECTING
        assert window.emergency_button.isEnabled()
        text = window.journal_view.toPlainText()
        assert "Состояние:" in text and "Обнаружено объектов:" in text
        assert "state_changed" not in text and "targets_observed" not in text
        assert "Захват: активен" in window.capture_state_label.text()
        assert "Движок: работает" in window.backend_state_label.text()
        assert "Симуляция" in window.mode_info_label.text()
        assert "Игровое поле: Test Field" in window.field_info_label.text()
        assert pump_until(
            qapp,
            lambda: window.engine.target is None or "—" not in window.target_info_label.text(),
        )

        assert pump_until(
            qapp,
            lambda: window.engine.state == SessionState.FARMING
            and window.pause_button.isEnabled()
            and "Сбор на поле" in window.status_label.text(),
        )
        window.pause_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.PAUSED)
        assert pump_until(qapp, lambda: "Пауза" in window.status_label.text())
        assert window.resume_button.isEnabled() and not window.pause_button.isEnabled()
        assert not window.start_button.isEnabled() and not window.field_combo.isEnabled()
        assert window.stop_button.isEnabled() and window.emergency_button.isEnabled()
        assert "Захват: пауза" in window.capture_state_label.text()

        window.resume_button.click()
        assert pump_until(
            qapp,
            lambda: window.engine.state in (SessionState.FARMING, SessionState.TARGETING, SessionState.COLLECTING, SessionState.VERIFYING)
            and not window.resume_button.isEnabled(),
        )
        qapp.processEvents()
        assert not window.resume_button.isEnabled()

        assert pump_until(qapp, lambda: window.stop_button.isEnabled())
        window.stop_button.click()
        assert pump_until(qapp, lambda: window.engine.state == SessionState.STOPPED)
        assert pump_until(qapp, lambda: "Состояние: Остановлено" in window.status_label.text())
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
        assert "Воспроизведение записи" in warnings[-1][2]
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
        assert "Реальное управление" in warnings[-1][2] and len(state["factory_calls"]) == 1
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
        assert "Распознавание в реальном времени" in window.mode_hint_label.text()
        assert "НЕ отправляются" in window.mode_hint_label.text()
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
        assert any(row.startswith("→ ЦЕЛЬ") and "Красная бомба" in row for row in target_rows)
        assert any("Концентрация" in row for row in target_rows)
        assert "Красная бомба" in window.target_info_label.text() and "90" in window.target_info_label.text()
        assert "red_bomb" not in window.target_info_label.text()
        assert "НЕ отправляется" in window.stats_label.text()
        assert "Распознавание в реальном времени" in window.status_label.text()
        assert "Захват: активен" in window.capture_state_label.text()
        assert not window.start_button.isEnabled() and window.stop_button.isEnabled()
        assert not window.pause_button.isEnabled() and not window.resume_button.isEnabled()
        journal = window.journal_view.toPlainText()
        assert "Распознавание в реальном времени запущено" in journal
        assert "Команды управления не отправляются" in journal
        assert "кадр #" in journal and "предлагаемая цель — Красная бомба" in journal

        window.stop_button.click()
        qapp.processEvents()
        assert "Распознавание в реальном времени: остановлено" in window.status_label.text()
        assert window.start_button.isEnabled()
        assert not created_sessions[0].is_running
        assert any(
            "Распознавание в реальном времени остановлено" in line
            for line in window.journal_view.toPlainText().splitlines()
        )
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
        assert pump_until(
            qapp, lambda: "Распознавание в реальном времени: ошибка" in window.status_label.text()
        )
        qapp.processEvents()
        assert "Захват: ошибка" in window.capture_state_label.text()
        journal = window.journal_view.toPlainText()
        assert "Ошибка распознавания в реальном времени: источник захвата недоступен" in journal
        assert "capture_unavailable" not in journal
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
        assert "Распознавание в реальном времени" in window.mode_info_label.text()
        assert "Распознавание в реальном времени: остановлено" in window.status_label.text()
        assert "НЕ отправляются" in window.mode_hint_label.text()
        window.mode_combo.setCurrentIndex(window.mode_combo.findData("simulate"))
        qapp.processEvents()
        assert "Симуляция" in window.mode_info_label.text()
        assert "Ожидание" in window.status_label.text() and "Симуляция" in window.status_label.text()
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
        assert "Симуляция" in text and "Распознавание в реальном времени" in text
        assert "Ограничения" in text and "не подтверждены" in text
        assert "Simulation" not in text and "Live Vision" not in text
        assert dialog.continue_button.text() == "Продолжить в Симуляции"
        dialog.continue_button.click()
        assert dialog.result() == dialog.DialogCode.Accepted
    finally:
        dialog.close()


def test_gui_default_is_fully_russian_with_localized_names_and_journal(qapp, catalog: Catalog, tmp_path: Path, monkeypatch) -> None:
    from ui.main_window import MainWindow

    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "data"))
    small, profile, factory, _state = make_factory(catalog, tmp_path)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        assert window.loc.locale == "ru_RU"
        assert window.start_button.text() == "Запустить"
        assert window.pause_button.text() == "Пауза"
        assert window.resume_button.text() == "Продолжить"
        assert window.stop_button.text() == "Остановить"
        assert window.emergency_button.text() == "Аварийная остановка"
        assert window.save_profile_button.text() == "Сохранить"
        assert window.save_as_button.text() == "Сохранить как…"
        assert window.refresh_windows_button.text() == "Найти окна"
        assert window.profile_group.title() == "Профиль и режим работы"
        assert window.field_group.title() == "Игровое поле и перемещение"
        assert window.tokens_group.title() == "Токены: включение и приоритеты"
        assert window.state_group.title() == "Состояние движка и служебных модулей"
        assert window.preview_group.title() == "Компьютерное зрение"
        assert window.objects_group.title() == "Обнаруженные объекты (тип, координаты, уверенность)"
        assert window.log_group.title() == "Журнал событий и ошибок"
        headers = [window.token_table.horizontalHeaderItem(i).text() for i in range(4)]
        assert headers == ["Токен", "Категория", "Собирать", "Приоритет токена"]
        assert [window.token_table.item(i, 0).text() for i in range(3)] == [
            "Концентрация",
            "Красная бомба",
            "Синяя бомба",
        ]
        assert [window.token_table.item(i, 1).text() for i in range(3)] == ["Токены", "Бомбы", "Бомбы"]
        assert window.profile_combo.currentText() == "По умолчанию"
        assert window.mode_combo.itemText(window.mode_combo.findData("live_vision")) == (
            "Распознавание в реальном времени"
        )
        assert window.mode_combo.itemText(window.mode_combo.findData("real")) == "Реальное управление"
        assert window.mode_combo.itemText(window.mode_combo.findData("replay")) == "Воспроизведение записи"
        assert window.language_combo.currentData() == "ru_RU"
        assert "Режим: Симуляция (синтетический мир)" in window.mode_info_label.text()
        assert "Ожидание — Симуляция (синтетический мир)" in window.status_label.text()
        assert window.real_consent_check.text().startswith("Автоматизация разрешена")
        assert "Язык применяется сразу" in window.language_combo.toolTip()
        journal = window.journal_view.toPlainText()
        assert "Phoenix Macro запущен. Режим по умолчанию: Симуляция" in journal
        assert "Ограничение: Реальные маршруты, клавиши и механика сбора" in journal
        assert "Simulation" not in journal and "Live Vision" not in journal
    finally:
        window.close()


def test_gui_language_switch_retranslates_preserves_edits_and_persists(
    qapp, catalog: Catalog, tmp_path: Path, monkeypatch
) -> None:
    from config.diagnostics import get_language
    from i18n import Translator
    from ui.main_window import MainWindow

    data_dir = tmp_path / "data"
    monkeypatch.setenv("PHOENIX_DATA_DIR", str(data_dir))
    small, profile, factory, state = make_factory(catalog, tmp_path, observation=make_observation("focus", 320, 180, confidence=0.96))
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        window.cannon_check.setChecked(True)
        window.threshold_spin.setValue(0.77)
        window._priority_spins["focus"].setValue(33)
        window._enabled_checks["focus"].setChecked(False)

        window.language_combo.setCurrentIndex(window.language_combo.findData("en_US"))
        qapp.processEvents()
        assert window.loc.locale == "en_US" and get_language() == "en_US"
        assert window.start_button.text() == "Start"
        assert window.pause_button.text() == "Pause"
        assert window.resume_button.text() == "Resume"
        assert window.stop_button.text() == "Stop"
        assert window.emergency_button.text() == "Emergency Stop"
        assert window.save_profile_button.text() == "Save"
        assert window.save_as_button.text() == "Save As…"
        assert window.profile_group.title() == "Profile and mode"
        assert window.state_group.title() == "Engine and service state"
        headers = [window.token_table.horizontalHeaderItem(i).text() for i in range(4)]
        assert headers == ["Token", "Category", "Collect", "Token priority"]
        assert [window.token_table.item(i, 0).text() for i in range(3)] == ["Focus", "Red Bomb", "Blue Bomb"]
        assert [window.token_table.item(i, 1).text() for i in range(3)] == ["Tokens", "Bombs", "Bombs"]
        assert window.profile_combo.currentText() == "Default"
        assert window.mode_combo.itemText(window.mode_combo.findData("live_vision")) == (
            "Live Vision (real-time recognition)"
        )
        assert window.mode_combo.currentText() == "Simulation (synthetic world)"
        assert "Mode: Simulation (synthetic world)" in window.mode_info_label.text()
        assert "Idle — Simulation (synthetic world)" in window.status_label.text()
        assert window.real_consent_check.text().startswith("Automation is permitted")
        # Unsaved UI edits survive the language switch.
        assert window.cannon_check.isChecked() is True
        assert window.threshold_spin.value() == pytest.approx(0.77)
        assert window._priority_spins["focus"].value() == 33
        assert window._enabled_checks["focus"].isChecked() is False
        journal = window.journal_view.toPlainText()
        assert "Interface language changed: English" in journal
        assert "Phoenix Macro запущен" not in journal and "Симуляция" not in journal

        # Engine events are displayed in English after switching.
        window.start_button.click()
        assert pump_until(
            qapp,
            lambda: window.engine is not None
            and window.engine.state in (SessionState.FARMING, SessionState.TARGETING, SessionState.COLLECTING)
            and window.objects_list.count() >= 1,
        )
        qapp.processEvents()
        assert "Focus" in window.objects_list.item(0).text()
        assert "confidence=0.96" in window.objects_list.item(0).text()
        assert any("State:" in line for line in window.journal_view.toPlainText().splitlines())
        assert any("Objects detected:" in line for line in window.journal_view.toPlainText().splitlines())
        assert window.capture_state_label.text() == "Capture: active"
        assert window.backend_state_label.text().startswith("Engine:")
        assert window.stop_button.isEnabled()
        window.emergency_button.click()
        assert pump_until(
            qapp,
            lambda: window.engine.state == SessionState.STOPPED and window.language_combo.isEnabled(),
        )
        assert "Emergency stop" in window.journal_view.toPlainText()
        # Language/configuration widgets can be changed only while idle/stopped.
        assert window.language_combo.isEnabled()
    finally:
        window.close()

    # A new window picks up the saved English locale when translator=get_language().
    window2 = MainWindow(
        small,
        tmp_path / "profiles",
        factory,
        initial_profile=profile,
        initial_mode="simulate",
        translator=Translator(get_language()),
    )
    try:
        assert window2.loc.locale == "en_US"
        assert window2.start_button.text() == "Start"
        assert window2.language_combo.currentData() == "en_US"
        window2.language_combo.setCurrentIndex(window2.language_combo.findData("ru_RU"))
        qapp.processEvents()
        assert window2.loc.locale == "ru_RU" and get_language() == "ru_RU"
        assert window2.start_button.text() == "Запустить"
        assert window2.token_table.item(0, 0).text() == "Концентрация"
        assert "Симуляция" in window2.mode_info_label.text()
    finally:
        window2.close()


def test_first_run_dialog_supports_english(qapp, catalog: Catalog) -> None:
    from config.diagnostics import build_environment_report
    from i18n import Translator
    from ui.first_run import FirstRunDialog

    dialog = FirstRunDialog(build_environment_report(catalog), Translator("en_US"))
    try:
        text = dialog.report_label.text()
        assert dialog.windowTitle() == "Phoenix Macro — First Run"
        assert "Welcome to Phoenix Macro" in dialog.heading_label.text()
        assert "Resources" in text and "Dependencies" in text
        assert "Default mode: Simulation" in text and "Live Vision" in text
        assert "Limitations and unavailable features" in text
        assert "Continue in Simulation" == dialog.continue_button.text()
        assert "Ресурсы" not in text and "Зависимости" not in text and "Симуляция" not in text
    finally:
        dialog.close()
