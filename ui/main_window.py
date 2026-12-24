"""Minimal PySide6 GUI for Phoenix Macro (no game logic lives here)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from capture.windows import WindowInfo, format_region, list_windows
from config import paths
from config.catalog import Catalog
from config.diagnostics import EnvironmentReport, build_environment_report
from config.models import ConfigError, Profile, TokenSetting, normalize_profile, validate_profile
from config.profile_store import ProfileStore
from engine.events import EngineEvent, EventKind
from engine.live_vision import LiveVisionSession, LiveVisionSnapshot
from engine.runtime import RuntimeBundle, RuntimeOptions
from engine.states import ACTIVE_STATES, SessionState
from vision.annotate import annotate_frame

logger = logging.getLogger("phoenix.ui")

MODE_TITLES = {
    "simulate": "Simulation (синтетический мир)",
    "replay": "Replay (записанные кадры)",
    "live_vision": "Live Vision (наблюдение без ввода)",
    "real": "Real (реальный ввод)",
}
MODE_HINTS = {
    "simulate": "Simulation: безопасный синтетический мир. Проверяет навигацию, приоритеты, сбор и проверку результата без Roblox и без реального ввода.",
    "replay": "Replay: воспроизведение сохранённых кадров из папки. Проверяет компьютерное зрение и выбор целей, никогда не отправляет реальный ввод.",
    "live_vision": "Live Vision: захват выбранного окна/области и OpenCV. Показывает найденные токены и предлагаемую цель AI Gather. Команды управления НЕ отправляются.",
    "real": "Real: реальное управление клавиатурой/мышью через pynput. Только для разрешённой тестовой среды. Нужно подтверждение и заголовок окна; при потере фокуса ввод прекращается.",
}
STATE_LABELS = {
    SessionState.IDLE: "Ожидание",
    SessionState.NAVIGATING: "Навигация к полю",
    SessionState.FARMING: "Сбор на поле",
    SessionState.TARGETING: "Выбор и приближение к цели",
    SessionState.COLLECTING: "Сбор цели",
    SessionState.VERIFYING: "Проверка результата",
    SessionState.PAUSED: "Пауза",
    SessionState.RECOVERING: "Восстановление",
    SessionState.STOPPED: "Остановлено",
}

RuntimeFactory = Callable[[RuntimeOptions, Profile], RuntimeBundle]
LiveVisionFactory = Callable[[Profile, RuntimeOptions, Callable[[LiveVisionSnapshot], None], Callable[[str], None]], LiveVisionSession]


class _GuiBridge(QObject):
    """Marshals worker-thread callbacks into the Qt GUI thread."""

    engine_event = Signal(object)
    live_snapshot = Signal(object)
    live_error = Signal(str)


class MainWindow(QMainWindow):
    def __init__(
        self,
        catalog: Catalog,
        profiles_dir: str | Path,
        runtime_factory: RuntimeFactory,
        *,
        initial_profile: Profile | None = None,
        initial_mode: str = "simulate",
        live_vision_factory: LiveVisionFactory | None = None,
        initial_options: RuntimeOptions | None = None,
        environment_report: EnvironmentReport | None = None,
    ) -> None:
        super().__init__()
        self.catalog = catalog
        self.profiles_dir = Path(profiles_dir)
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self._store = ProfileStore(self.profiles_dir, catalog)
        self._runtime_factory = runtime_factory
        self._live_vision_factory = live_vision_factory
        self._initial_options = initial_options or RuntimeOptions(mode=initial_mode, journal_path=None)

        profile = initial_profile or catalog.default_profile()
        try:
            profile = validate_profile(normalize_profile(profile, catalog), catalog)
        except ConfigError:
            profile = catalog.default_profile()
        self._base_profile = profile.copy()
        self._mode = initial_mode if initial_mode in MODE_TITLES else "simulate"

        self.bundle: RuntimeBundle | None = None
        self.engine: Any = None
        self.runner: Any = None
        self._engine_listener: Any = None
        self._start_pending = False
        self._live_session: LiveVisionSession | None = None
        self._live_error: str | None = None
        self._live_snapshot: LiveVisionSnapshot | None = None
        self._waiting_focus = False
        self._backend_error: str | None = None
        self._shutdown_done = False
        self._closing = False
        self._updating_profile_combo = False
        self._last_preview_key: tuple | None = None
        self._windows_by_title: dict[str, WindowInfo] = {}
        self._initial_region_text = (
            format_region(self._initial_options.region) if self._initial_options.region else ""
        )

        self._enabled_checks: dict[str, QCheckBox] = {}
        self._priority_spins: dict[str, QSpinBox] = {}

        self._bridge = _GuiBridge(self)
        self._bridge.engine_event.connect(self._on_engine_event)
        self._bridge.live_snapshot.connect(self._on_live_snapshot)
        self._bridge.live_error.connect(self._on_live_error)

        self.setWindowTitle("Phoenix Macro — Bees Farm MVP")
        self.resize(1240, 820)

        self._build_ui()
        self._apply_profile_to_widgets(self._base_profile)
        self._set_mode_combo(self._mode)
        self._refresh_windows(select_title=self._initial_options.window_title or "Roblox")
        self._apply_initial_options()
        self._refresh_profile_combo(self._base_profile.name)
        self._connect_dynamic_signals()
        self._mode_changed()
        self._environment_report = environment_report or self._safe_environment_report()
        self._log_startup_info()
        self._update_status()
        self._update_controls()

        self._preview_timer = QTimer(self)
        self._preview_timer.setInterval(200)
        self._preview_timer.timeout.connect(self._tick_preview)
        self._preview_timer.start()

    # ------------------------------------------------------------------ construction helpers
    def _build_ui(self) -> None:
        root = QWidget(self)
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        splitter = QSplitter(Qt.Orientation.Horizontal, root)
        outer.addWidget(splitter)

        # ======================= left panel: configuration
        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)

        profile_group = QGroupBox("Профиль и режим работы", left)
        profile_layout = QGridLayout(profile_group)
        profile_layout.addWidget(QLabel("Профиль:", profile_group), 0, 0)
        self.profile_combo = QComboBox(profile_group)
        self.profile_combo.setMinimumWidth(170)
        profile_layout.addWidget(self.profile_combo, 0, 1)
        self.save_profile_button = QPushButton("Сохранить", profile_group)
        self.save_profile_button.setToolTip("Сохранить текущие настройки в выбранный профиль")
        self.save_as_button = QPushButton("Сохранить как…", profile_group)
        profile_layout.addWidget(self.save_profile_button, 0, 2)
        profile_layout.addWidget(self.save_as_button, 0, 3)

        profile_layout.addWidget(QLabel("Режим:", profile_group), 1, 0)
        self.mode_combo = QComboBox(profile_group)
        for key in ("simulate", "replay", "live_vision", "real"):
            self.mode_combo.addItem(MODE_TITLES[key], key)
        profile_layout.addWidget(self.mode_combo, 1, 1, 1, 3)

        self.mode_hint_label = QLabel(profile_group)
        self.mode_hint_label.setWordWrap(True)
        self.mode_hint_label.setStyleSheet("color: #444;")
        profile_layout.addWidget(self.mode_hint_label, 2, 0, 1, 4)

        profile_layout.addWidget(QLabel("Окно (заголовок):", profile_group), 3, 0)
        self.window_combo = QComboBox(profile_group)
        self.window_combo.setEditable(True)
        self.window_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.window_combo.setToolTip("Заголовок/подстрока окна игры (например, Roblox). Для Live Vision задаёт область захвата, для Real — контроль фокуса.")
        profile_layout.addWidget(self.window_combo, 3, 1, 1, 2)
        self.refresh_windows_button = QPushButton("Найти окна", profile_group)
        self.refresh_windows_button.setToolTip("Обновить список видимых окон (Windows/macOS; на Linux укажите область вручную)")
        profile_layout.addWidget(self.refresh_windows_button, 3, 3)

        profile_layout.addWidget(QLabel("Область (left,top,width,height):", profile_group), 4, 0)
        self.region_edit = QLineEdit(profile_group)
        self.region_edit.setPlaceholderText("пусто = выбранное окно или весь экран")
        profile_layout.addWidget(self.region_edit, 4, 1, 1, 3)

        profile_layout.addWidget(QLabel("Кадры Replay (папка):", profile_group), 5, 0)
        self.frames_edit = QLineEdit(profile_group)
        self.frames_edit.setPlaceholderText("папка с PNG/JPG кадрами")
        profile_layout.addWidget(self.frames_edit, 5, 1, 1, 2)
        self.browse_frames_button = QPushButton("Обзор…", profile_group)
        profile_layout.addWidget(self.browse_frames_button, 5, 3)

        self.real_consent_check = QCheckBox(
            "Подтверждаю: автоматизация разрешена правилами игры/платформы (только разрешённая среда)",
            profile_group,
        )
        profile_layout.addWidget(self.real_consent_check, 6, 0, 1, 4)

        profile_layout.addWidget(QLabel("Порог OpenCV:", profile_group), 7, 0)
        self.threshold_spin = QDoubleSpinBox(profile_group)
        self.threshold_spin.setRange(0.50, 1.00)
        self.threshold_spin.setSingleStep(0.01)
        self.threshold_spin.setDecimals(2)
        self.threshold_spin.setValue(self._base_profile.confidence_threshold)
        self.threshold_spin.setToolTip("Минимальная уверенность распознавания (0.50–1.00). Применяется при следующем запуске.")
        profile_layout.addWidget(self.threshold_spin, 7, 1)
        threshold_hint = QLabel("применяется при следующем запуске", profile_group)
        threshold_hint.setStyleSheet("color: #666;")
        profile_layout.addWidget(threshold_hint, 7, 2, 1, 2)
        left_layout.addWidget(profile_group)

        field_group = QGroupBox("Поле и перемещение", left)
        field_layout = QVBoxLayout(field_group)
        field_row = QHBoxLayout()
        field_row.addWidget(QLabel("Целевое поле:", field_group))
        self.field_combo = QComboBox(field_group)
        for field_id in self.catalog.field_order:
            self.field_combo.addItem(self.catalog.fields[field_id].name, field_id)
        field_row.addWidget(self.field_combo, 1)
        field_layout.addLayout(field_row)
        self.cannon_check = QCheckBox("Использовать пушку (если маршрут настроен)", field_group)
        field_layout.addWidget(self.cannon_check)
        left_layout.addWidget(field_group)

        tokens_group = QGroupBox("Токены: включение и приоритеты", left)
        tokens_layout = QVBoxLayout(tokens_group)
        self.token_table = QTableWidget(len(self.catalog.token_order), 4, tokens_group)
        self.token_table.setHorizontalHeaderLabels(["Токен", "Категория", "Собирать", "Приоритет"])
        self.token_table.verticalHeader().setVisible(False)
        self.token_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.token_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header = self.token_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        for row, token_id in enumerate(self.catalog.token_order):
            definition = self.catalog.tokens[token_id]
            name_item = QTableWidgetItem(definition.label)
            name_item.setToolTip(f"{token_id} · {definition.asset_path}")
            self.token_table.setItem(row, 0, name_item)
            self.token_table.setItem(row, 1, QTableWidgetItem(definition.category))
            check = QCheckBox(self.token_table)
            check.setChecked(True)
            self.token_table.setCellWidget(row, 2, check)
            spin = QSpinBox(self.token_table)
            spin.setRange(0, 100)
            spin.setValue(50)
            self.token_table.setCellWidget(row, 3, spin)
            self._enabled_checks[token_id] = check
            self._priority_spins[token_id] = spin
        tokens_layout.addWidget(self.token_table)
        left_layout.addWidget(tokens_group, 1)

        # ======================= right panel: controls, status, preview, log
        right = QWidget(splitter)
        right_layout = QVBoxLayout(right)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("Старт", right)
        self.pause_button = QPushButton("Пауза", right)
        self.resume_button = QPushButton("Продолжить", right)
        self.stop_button = QPushButton("Стоп", right)
        self.emergency_button = QPushButton("Аварийная остановка", right)
        self.emergency_button.setStyleSheet("QPushButton { color: #b00020; font-weight: bold; }")
        for button in (
            self.start_button,
            self.pause_button,
            self.resume_button,
            self.stop_button,
            self.emergency_button,
        ):
            buttons.addWidget(button)
        right_layout.addLayout(buttons)

        state_group = QGroupBox("Состояние движка и backend", right)
        state_layout = QGridLayout(state_group)
        self.status_label = QLabel(state_group)
        font = self.status_label.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 1)
        self.status_label.setFont(font)
        state_layout.addWidget(self.status_label, 0, 0, 1, 2)
        self.capture_state_label = QLabel("Захват: неактивен", state_group)
        self.backend_state_label = QLabel("Backend: готов", state_group)
        state_layout.addWidget(self.capture_state_label, 1, 0)
        state_layout.addWidget(self.backend_state_label, 1, 1)
        self.mode_info_label = QLabel("Режим: —", state_group)
        self.field_info_label = QLabel("Поле: —", state_group)
        self.route_info_label = QLabel("Маршрут: —", state_group)
        self.target_info_label = QLabel("Текущая цель: —", state_group)
        state_layout.addWidget(self.mode_info_label, 2, 0)
        state_layout.addWidget(self.field_info_label, 2, 1)
        state_layout.addWidget(self.route_info_label, 3, 0)
        state_layout.addWidget(self.target_info_label, 3, 1)
        self.stats_label = QLabel(state_group)
        self.stats_label.setWordWrap(True)
        state_layout.addWidget(self.stats_label, 4, 0, 1, 2)
        self.templates_info_label = QLabel(state_group)
        self.templates_info_label.setWordWrap(True)
        self.templates_info_label.setStyleSheet("color: #555;")
        state_layout.addWidget(self.templates_info_label, 5, 0, 1, 2)
        right_layout.addWidget(state_group)

        preview_group = QGroupBox("Компьютерное зрение", right)
        preview_layout = QVBoxLayout(preview_group)
        preview_header = QHBoxLayout()
        preview_header.addWidget(QLabel("Предпросмотр захватываемого изображения:", preview_group))
        preview_header.addStretch(1)
        self.objects_count_label = QLabel("Найдено: 0", preview_group)
        preview_header.addWidget(self.objects_count_label)
        preview_layout.addLayout(preview_header)
        self.preview_label = QLabel("Предпросмотр появится после запуска захвата", preview_group)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(320, 190)
        self.preview_label.setMaximumHeight(250)
        self.preview_label.setStyleSheet("background-color: #111; color: #bbb;")
        preview_layout.addWidget(self.preview_label)
        right_layout.addWidget(preview_group)

        objects_group = QGroupBox("Обнаруженные объекты (тип, координаты, уверенность)", right)
        objects_layout = QVBoxLayout(objects_group)
        self.objects_list = QListWidget(objects_group)
        self.objects_list.setMaximumHeight(95)
        objects_layout.addWidget(self.objects_list)
        right_layout.addWidget(objects_group)

        log_group = QGroupBox("Журнал событий и ошибок", right)
        log_layout = QVBoxLayout(log_group)
        self.journal_view = QPlainTextEdit(log_group)
        self.journal_view.setReadOnly(True)
        self.journal_view.setMaximumBlockCount(1000)
        log_layout.addWidget(self.journal_view)
        right_layout.addWidget(log_group, 1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([520, 720])

    def _connect_dynamic_signals(self) -> None:
        self.start_button.clicked.connect(self._start_clicked)
        self.pause_button.clicked.connect(self._pause_clicked)
        self.resume_button.clicked.connect(self._resume_clicked)
        self.stop_button.clicked.connect(self._stop_clicked)
        self.emergency_button.clicked.connect(self._emergency_clicked)
        self.save_profile_button.clicked.connect(self._save_profile_clicked)
        self.save_as_button.clicked.connect(self._save_profile_dialog)
        self.profile_combo.currentTextChanged.connect(self._on_profile_combo_changed)
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.window_combo.currentTextChanged.connect(self._on_window_title_changed)
        self.refresh_windows_button.clicked.connect(self._refresh_windows_clicked)
        self.browse_frames_button.clicked.connect(self._browse_frames_clicked)
        self.field_combo.currentIndexChanged.connect(self._on_field_changed)
        for check in self._enabled_checks.values():
            check.stateChanged.connect(self._on_token_settings_changed)

    def _safe_environment_report(self) -> EnvironmentReport:
        try:
            return build_environment_report(self.catalog)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("cannot build environment report: %s", exc)
            return EnvironmentReport(
                python_version="?",
                platform_name="?",
                frozen=paths.is_frozen(),
                assets_dir=str(self.catalog.asset_dir),
                assets_ok=True,
                template_count=len(self.catalog.token_order),
                field_count=len(self.catalog.field_order),
                fields_file=str(paths.fields_catalog_path()),
                fields_ok=True,
                profiles_dir=str(self.profiles_dir),
                logs_dir=str(paths.default_logs_dir()),
                packages={},
            )

    def _log_startup_info(self) -> None:
        report = self._environment_report
        mode = self._current_mode()
        self._append_journal("Phoenix Macro запущен. Режим по умолчанию: Simulation (без реального ввода).")
        self._append_journal(f"Ресурсы: {report.template_count} шаблонов токенов, {report.field_count} полей; {report.assets_dir}")
        missing_required = ", ".join(report.missing_required) if report.missing_required else "нет"
        missing_optional = ", ".join(report.missing_optional) if report.missing_optional else "нет"
        self._append_journal(f"Зависимости: обязательные отсутствуют: {missing_required}; опциональные отсутствуют: {missing_optional}")
        for limitation in report.limitations:
            self._append_journal(f"Ограничение: {limitation}")
        self._append_journal(f"Профили: {self.profiles_dir}; журналы: {report.logs_dir}")
        if mode != "simulate":
            self._append_journal(f"Выбран режим: {MODE_TITLES[mode]}")

    # ------------------------------------------------------------------ initial options/mode/windows
    def _set_mode_combo(self, mode: str) -> None:
        index = self.mode_combo.findData(mode)
        self.mode_combo.blockSignals(True)
        self.mode_combo.setCurrentIndex(index if index >= 0 else 0)
        self.mode_combo.blockSignals(False)
        self._mode = self.mode_combo.currentData() or "simulate"

    def _apply_initial_options(self) -> None:
        opts = self._initial_options
        self.frames_edit.setText(opts.frames_dir or "")
        self.region_edit.setText(format_region(opts.region) if opts.region else "")
        self.window_combo.setCurrentText(opts.window_title or self.window_combo.currentText() or "Roblox")
        self.real_consent_check.setChecked(bool(opts.allow_real_input))

    def _current_mode(self) -> str:
        data = self.mode_combo.currentData() if hasattr(self, "mode_combo") else self._mode
        return str(data) if data in MODE_TITLES else "simulate"

    def _refresh_windows(self, select_title: str | None = None, *, populate_region: bool = False) -> None:
        current = (select_title or self.window_combo.currentText()).strip() or "Roblox"
        try:
            windows = list_windows()
        except Exception:
            logger.exception("window enumeration failed")
            windows = []
        self._windows_by_title = {}
        titles: list[str] = []
        for info in windows:
            title = info.title.strip()
            if title and title not in self._windows_by_title:
                self._windows_by_title[title] = info
                titles.append(title)
        self.window_combo.blockSignals(True)
        self.window_combo.clear()
        if titles:
            self.window_combo.addItems(titles)
        if current and self.window_combo.findText(current) < 0:
            self.window_combo.insertItem(0, current)
        self.window_combo.setCurrentText(current if current else (titles[0] if titles else "Roblox"))
        self.window_combo.blockSignals(False)
        if populate_region:
            info = self._windows_by_title.get(self.window_combo.currentText())
            if info is not None:
                self.region_edit.setText(format_region(info.region))

    def _on_window_title_changed(self, text: str) -> None:
        info = self._windows_by_title.get(text.strip())
        if info is not None and self._current_mode() in ("live_vision", "real"):
            self.region_edit.setText(format_region(info.region))
        if self._current_mode() == "real":
            self._update_controls()

    def _refresh_windows_clicked(self) -> None:
        self._refresh_windows(populate_region=True)
        self._append_journal(f"Найдено окон: {len(self._windows_by_title)}. Выбрано: {self.window_combo.currentText() or '—'}")
        self._update_controls()

    def _browse_frames_clicked(self) -> None:
        start_dir = self.frames_edit.text().strip() or str(Path.cwd())
        directory = QFileDialog.getExistingDirectory(self, "Выберите папку с кадрами для Replay", start_dir)
        if directory:
            self.frames_edit.setText(directory)
            self._update_controls()

    # ------------------------------------------------------------------ profile/widget binding
    def _apply_profile_to_widgets(self, profile: Profile) -> None:
        index = self.field_combo.findData(profile.field_id)
        if index >= 0:
            self.field_combo.setCurrentIndex(index)
        self.cannon_check.setChecked(profile.cannon_enabled)
        self.threshold_spin.setValue(profile.confidence_threshold)
        settings = profile.token_map()
        for token_id in self.catalog.token_order:
            setting = settings.get(token_id) or TokenSetting(token_id, True, 50)
            self._enabled_checks[token_id].setChecked(setting.enabled)
            self._priority_spins[token_id].setValue(setting.priority)
        self._base_profile = profile.copy()
        self._update_templates_info()
        self._on_field_changed()

    def _profile_from_ui(self) -> Profile:
        profile = self._base_profile.copy()
        profile.field_id = str(self.field_combo.currentData())
        profile.cannon_enabled = self.cannon_check.isChecked()
        profile.confidence_threshold = float(self.threshold_spin.value())
        profile.tokens = [
            TokenSetting(
                token_id,
                self._enabled_checks[token_id].isChecked(),
                int(self._priority_spins[token_id].value()),
            )
            for token_id in self.catalog.token_order
        ]
        return validate_profile(normalize_profile(profile, self.catalog), self.catalog)

    def _refresh_profile_combo(self, selected_name: str | None = None) -> None:
        names = [Path(name).stem for name in self._store.list_profiles()]
        selected = selected_name or self._base_profile.name
        if selected and selected not in names:
            names.insert(0, selected)
        if not names:
            names = [self._base_profile.name]
        self._updating_profile_combo = True
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        self.profile_combo.addItems(names)
        self.profile_combo.setCurrentText(selected if selected in names else names[0])
        self.profile_combo.blockSignals(False)
        self._updating_profile_combo = False

    def _on_profile_combo_changed(self, name: str) -> None:
        if self._updating_profile_combo or self._closing:
            return
        name = name.strip()
        if not name or not self._config_controls_enabled():
            return
        if not (self.profiles_dir / f"{name}.json").is_file():
            return
        self._load_profile_from(self.profiles_dir / f"{name}.json")

    def _save_profile_clicked(self) -> None:
        name = self.profile_combo.currentText().strip()
        if not name:
            self._save_profile_dialog()
            return
        self._save_profile_to(self.profiles_dir / f"{name}.json")

    def _save_profile_dialog(self) -> None:
        default = self.profiles_dir / f"{self._base_profile.name or 'profile'}.json"
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить профиль", str(default), "JSON (*.json)")
        if path:
            self._save_profile_to(path)

    def _save_profile_to(self, path: str | Path) -> bool:
        target = Path(path)
        if target.suffix.lower() != ".json":
            target = target.with_suffix(".json")
        try:
            profile = self._profile_from_ui()
            profile.name = target.stem
            profile = validate_profile(normalize_profile(profile, self.catalog), self.catalog)
            saved = self._store.save(profile, str(target))
        except (ConfigError, OSError, ValueError) as exc:
            self._show_error("Ошибка сохранения профиля", str(exc))
            return False
        self._base_profile = profile.copy()
        selected = profile.name if saved.parent.resolve() == self.profiles_dir.resolve() else self.profile_combo.currentText()
        self._refresh_profile_combo(selected)
        self._append_journal(f"Профиль сохранён: {saved}")
        return True

    def _load_profile_from(self, path: str | Path) -> bool:
        try:
            loaded = self._store.load_file(Path(path))
        except (ConfigError, OSError, ValueError) as exc:
            self._show_error("Ошибка загрузки профиля", str(exc))
            return False
        self._apply_profile_to_widgets(loaded)
        if Path(path).resolve().parent == self.profiles_dir.resolve():
            self._refresh_profile_combo(loaded.name)
        self._append_journal(f"Профиль загружен: {path}")
        self._update_status()
        self._update_controls()
        return True

    def _on_field_changed(self, *_args) -> None:
        field_id = self.field_combo.currentData()
        if field_id and field_id in self.catalog.fields:
            self.field_info_label.setText(f"Поле: {self.catalog.fields[field_id].name}")
        if self.engine is None:
            self.route_info_label.setText("Маршрут: —")

    def _on_token_settings_changed(self, *_args) -> None:
        self._update_templates_info()

    def _update_templates_info(self) -> None:
        enabled = sum(1 for check in self._enabled_checks.values() if check.isChecked())
        self.templates_info_label.setText(
            f"Шаблоны из assets/: загружено {len(self.catalog.token_order)} "
            f"(включено {enabled}) · полей: {len(self.catalog.field_order)} · {self.catalog.asset_dir}"
        )
        self.templates_info_label.setToolTip(
            "Шаблоны загружаются автоматически из assets/ (PNG); добавьте новый PNG, чтобы он появился в таблице."
        )

    # ------------------------------------------------------------------ mode helpers
    def _mode_changed(self, *_args) -> None:
        mode = self._current_mode()
        previous_mode = self._mode
        self._mode = mode
        if (
            previous_mode != mode
            and self.engine is not None
            and self.engine.state in (SessionState.IDLE, SessionState.STOPPED)
            and self._live_session is None
        ):
            # Switching mode after a stopped session discards the old engine
            # so the UI shows a clean idle state for the newly selected mode.
            self._dispose_bundle()
            self._objects_list_clear()
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("Предпросмотр появится после запуска захвата")
            self._last_preview_key = None
            self._backend_error = None
            self._waiting_focus = False
        self.mode_hint_label.setText(MODE_HINTS.get(mode, ""))
        self.mode_info_label.setText(f"Режим: {MODE_TITLES.get(mode, mode)}")
        if self.engine is None and self._live_session is None:
            self.route_info_label.setText("Маршрут: —")
            self.target_info_label.setText("Предлагаемая цель: —" if mode == "live_vision" else "Текущая цель: —")
        self._update_status()
        self._update_controls()

    def _parse_region_text(self, text: str) -> tuple[int, int, int, int] | None:
        text = text.strip()
        if not text:
            return None
        parts = [part.strip() for part in text.replace("x", ",").replace(";", ",").split(",") if part.strip()]
        if len(parts) != 4:
            raise ConfigError("Область захвата: укажите 4 числа left,top,width,height (например, 0,0,1280,720).")
        try:
            left, top, width, height = (int(part) for part in parts)
        except ValueError as exc:
            raise ConfigError("Область захвата: координаты и размеры должны быть целыми числами.") from exc
        if width <= 0 or height <= 0:
            raise ConfigError("Область захвата: ширина и высота должны быть положительными.")
        return (left, top, width, height)

    def _resolve_region(self) -> tuple[int, int, int, int] | None:
        region = self._parse_region_text(self.region_edit.text())
        if region is not None:
            return region
        if self._current_mode() in ("live_vision", "real"):
            info = self._windows_by_title.get(self.window_combo.currentText().strip())
            if info is not None:
                return info.region
        return None

    def _build_runtime_options(self, mode: str) -> RuntimeOptions:
        region = self._resolve_region()
        frames_dir = self.frames_edit.text().strip() or None
        window_title = self.window_combo.currentText().strip() or None
        allow_real = self.real_consent_check.isChecked()
        if mode == "replay" and not frames_dir:
            raise ConfigError("Для режима Replay выберите папку с записанными кадрами (PNG/JPG).")
        if mode == "real":
            if not allow_real:
                raise ConfigError(
                    "Режим Real выключен по умолчанию. Подтвердите, что автоматизация разрешена правилами игры и платформы."
                )
            if not window_title:
                raise ConfigError("Для режима Real укажите заголовок окна игры (например, Roblox) для контроля фокуса.")
        return RuntimeOptions(
            mode=mode,
            frames_dir=frames_dir,
            region=region,
            window_title=window_title,
            allow_real_input=allow_real,
            tick_interval_s=0.06,
            loop_frames=True,
            journal_path=str(paths.default_logs_dir() / "journal.jsonl"),
            focus_grace_s=5.0,
        )

    # ------------------------------------------------------------------ live vision
    def _start_live_vision(self) -> None:
        try:
            profile = self._profile_from_ui()
            options = self._build_runtime_options("live_vision")
        except ConfigError as exc:
            self._show_error("Ошибка настроек Live Vision", str(exc))
            return
        if self._live_vision_factory is None:
            self._show_error("Live Vision недоступен", "Фабрика Live Vision не настроена.")
            return
        self._dispose_bundle()
        self._dispose_live()
        self._live_error = None
        self._live_snapshot = None
        self._objects_list_clear()
        self.preview_label.setPixmap(QPixmap())
        self.preview_label.setText("Live Vision запускается…")
        try:
            session = self._live_vision_factory(
                profile,
                options,
                self._bridge.live_snapshot.emit,
                self._bridge.live_error.emit,
            )
        except Exception as exc:
            self._show_error("Не удалось запустить Live Vision", str(exc))
            return
        self._live_session = session
        self._base_profile = profile.copy()
        self._append_journal(
            f"Live Vision запущен: область={options.region if options.region is not None else 'весь экран'}, "
            f"порог={profile.confidence_threshold:.2f}. Команды управления не отправляются."
        )
        self._update_status()
        self._update_controls()
        try:
            session.start()
        except Exception as exc:
            self._on_live_error(str(exc))

    def _stop_live(self, reason: str = "user_stop") -> None:
        session = self._live_session
        self._live_session = None
        if session is not None:
            try:
                session.stop()
            except Exception:
                logger.exception("error stopping Live Vision")
            try:
                session.close()
            except Exception:
                logger.exception("error closing Live Vision")
            self._append_journal(f"Live Vision остановлен ({reason}). Ввод не отправлялся.")
        self._live_error = None
        self._update_status()
        self._update_controls()

    def _dispose_live(self) -> None:
        session = self._live_session
        self._live_session = None
        if session is not None:
            try:
                session.stop()
            except Exception:
                pass
            try:
                session.close()
            except Exception:
                pass

    def _on_live_snapshot(self, snapshot: LiveVisionSnapshot) -> None:
        if self._closing:
            return
        if not snapshot.capture_ok:
            self._on_live_error(snapshot.error or "ошибка захвата")
            return
        self._live_snapshot = snapshot
        self._live_error = None
        proposed = snapshot.proposed.observation if snapshot.proposed is not None else None
        self._update_preview(snapshot.frame, snapshot.observations, proposed)
        self._set_objects(snapshot.observations, proposed)
        if snapshot.proposed is not None:
            target = snapshot.proposed
            self.target_info_label.setText(
                f"Предлагаемая цель: {target.token_type} (приоритет {target.priority}, conf {target.confidence:.2f})"
            )
            target_text = f"{target.token_type} p={target.priority}"
        else:
            self.target_info_label.setText("Предлагаемая цель: —")
            target_text = "нет"
        self._append_journal(
            f"Live Vision #{snapshot.frame_index}: найдено {len(snapshot.observations)}, цель: {target_text}"
        )
        self._update_status()
        self._update_controls()

    def _on_live_error(self, message: str) -> None:
        if self._closing:
            return
        self._live_error = message
        session = self._live_session
        self._live_session = None
        if session is not None:
            try:
                session.stop(timeout=0.5)
            except Exception:
                pass
            try:
                session.close()
            except Exception:
                pass
        self._append_journal(f"ОШИБКА Live Vision: {message}")
        self._update_status()
        self._update_controls()

    # ------------------------------------------------------------------ runtime bundle
    def _attach_engine(self, bundle: RuntimeBundle) -> None:
        self.bundle = bundle
        self.engine = bundle.engine
        self.runner = bundle.runner
        self._engine_listener = self._bridge.engine_event.emit
        self.engine.add_listener(self._engine_listener)

    def _dispose_bundle(self) -> None:
        bundle = self.bundle
        engine = self.engine
        listener = self._engine_listener
        self.bundle = None
        self.engine = None
        self.runner = None
        self._engine_listener = None
        self._start_pending = False
        if engine is not None and listener is not None:
            try:
                engine.remove_listener(listener)
            except Exception:
                pass
        if bundle is not None:
            try:
                bundle.close()
            except Exception:
                logger.exception("error closing runtime bundle")

    # ------------------------------------------------------------------ button handlers
    def _start_clicked(self) -> None:
        mode = self._current_mode()
        if mode == "live_vision":
            self._start_live_vision()
            return
        try:
            profile = self._profile_from_ui()
            options = self._build_runtime_options(mode)
        except ConfigError as exc:
            self._show_error("Ошибка настроек", str(exc))
            return
        self._dispose_live()
        self._dispose_bundle()
        self._start_pending = True
        self._backend_error = None
        self._waiting_focus = False
        self.route_info_label.setText("Маршрут: —")
        self.target_info_label.setText("Текущая цель: —")
        self._set_objects([], None)
        self._last_preview_key = None
        self._append_journal(
            f"Запуск сессии: режим={MODE_TITLES[mode]}, профиль={profile.name}, поле={profile.field_id}, "
            f"пушка={'вкл' if profile.cannon_enabled else 'выкл'}, порог={profile.confidence_threshold:.2f}"
        )
        try:
            bundle = self._runtime_factory(options, profile)
        except Exception as exc:
            self._start_pending = False
            self._show_error("Не удалось запустить режим", str(exc))
            self._update_status()
            self._update_controls()
            return
        self._attach_engine(bundle)
        self._base_profile = profile.copy()
        try:
            mode_name = self._current_mode()
            from config.diagnostics import save_last_mode

            save_last_mode(mode_name)
        except Exception:
            pass
        self._update_status()
        self._update_controls()
        try:
            self.runner.start(profile)
        except Exception as exc:
            self._start_pending = False
            self._show_error("Ошибка запуска движка", str(exc))
            self._dispose_bundle()
            self._update_status()
            self._update_controls()

    def _pause_clicked(self) -> None:
        if self.runner is not None and self._live_session is None:
            self.runner.pause()

    def _resume_clicked(self) -> None:
        if self.runner is not None and self._live_session is None:
            self.runner.resume()

    def _stop_clicked(self) -> None:
        if self._live_session is not None:
            self._stop_live("user_stop")
        elif self.runner is not None:
            self.runner.stop()

    def _emergency_clicked(self) -> None:
        self._append_journal("Нажата аварийная остановка.")
        if self._live_session is not None:
            self._stop_live("emergency_stop")
        elif self.runner is not None:
            self.runner.emergency_stop("gui_emergency_stop")

    def _show_error(self, title: str, message: str) -> None:
        self._append_journal(f"ОШИБКА — {title}: {message}")
        QMessageBox.warning(self, title, message)

    # ------------------------------------------------------------------ engine events
    def _on_engine_event(self, event: EngineEvent) -> None:
        if self._closing or self.engine is None:
            return
        self._start_pending = False
        self._append_journal(f"[{event.timestamp:8.3f}] {event.state:10s} {event.kind}: {event.message}")
        if event.kind == EventKind.WAITING_FOR_FOCUS:
            self._waiting_focus = True
        elif event.kind in (EventKind.FOCUS_ACQUIRED, EventKind.FAULT):
            self._waiting_focus = False
        if event.kind == EventKind.ROUTE_SELECTED:
            data = event.data
            self.route_info_label.setText(
                f"Маршрут: {data.get('route_id', '—')} ({data.get('route_method', '—')})"
            )
            field_id = data.get("field_id")
            if field_id in self.catalog.fields:
                self.field_info_label.setText(f"Поле: {self.catalog.fields[field_id].name}")
        elif event.kind == EventKind.TARGET_SELECTED:
            target = event.data.get("target", {})
            self.target_info_label.setText(
                f"Текущая цель: {target.get('token_type', '—')} (приоритет {target.get('priority', '—')}, "
                f"conf {target.get('confidence', 0.0):.2f})"
            )
        elif event.kind == EventKind.TARGET_SWITCHED:
            target = event.data.get("to", {})
            self.target_info_label.setText(
                f"Текущая цель: {target.get('token_type', '—')} (приоритет {target.get('priority', '—')}, "
                f"переключение: {event.data.get('reason', '—')})"
            )
        elif event.kind in (EventKind.TARGET_LOST, EventKind.COLLECT_CONFIRMED, EventKind.COLLECT_UNCONFIRMED):
            self.target_info_label.setText("Текущая цель: —")
        elif event.kind == EventKind.TARGETS_OBSERVED:
            observations = event.data.get("observations", [])
            # Engine keeps last frame/observations; refresh preview immediately.
            self._refresh_engine_preview(observations)
        if event.kind == EventKind.FAULT:
            self._backend_error = str(event.data.get("fault") or "fault")
            self._waiting_focus = False
        elif event.kind == EventKind.STATE_CHANGED and event.data.get("to") == "NAVIGATING":
            self._backend_error = None
        self._update_status()
        self._update_controls()
        if self.engine is not None and self.engine.state == SessionState.STOPPED and not self._start_pending:
            self._waiting_focus = False

    # ------------------------------------------------------------------ preview and object list
    def _objects_list_clear(self) -> None:
        self.objects_list.clear()
        self.objects_count_label.setText("Найдено: 0")

    def _set_objects(self, observations: list[Any], proposed: Any = None, priorities: dict[str, int] | None = None) -> None:
        self.objects_list.clear()
        proposed_key = None
        if proposed is not None:
            proposed_key = (proposed.token_type, proposed.bbox)
        for obs in observations:
            marker = ""
            if proposed_key is not None and (obs.token_type, obs.bbox) == proposed_key:
                marker = "→ ЦЕЛЬ  "
            extra = ""
            if priorities and obs.token_type in priorities:
                extra = f"  p={priorities[obs.token_type]}"
            self.objects_list.addItem(
                f"{marker}{obs.token_type}  conf={obs.confidence:.2f}  "
                f"x={obs.center[0]:.0f}, y={obs.center[1]:.0f}{extra}"
            )
        self.objects_count_label.setText(f"Найдено: {len(observations)}")

    def _refresh_engine_preview(self, observations_payload: list[dict] | None = None) -> None:
        if self.engine is None:
            return
        observations = self.engine.last_observations
        frame = self.engine.last_frame
        if frame is None:
            return
        self._update_preview(frame, observations, None)
        self._set_objects(observations, None)
        self._last_preview_key = self._frame_key(frame, observations)

    def _frame_key(self, frame: Any, observations: list[Any]) -> tuple:
        return (
            getattr(frame, "sequence", None),
            round(float(getattr(frame, "timestamp", 0.0) or 0.0), 4),
            tuple((obs.token_type, obs.bbox, round(obs.confidence, 3)) for obs in observations),
        )

    def _tick_preview(self) -> None:
        if self._closing or self.engine is None or self._live_session is not None:
            return
        frame = self.engine.last_frame
        if frame is None:
            return
        observations = self.engine.last_observations
        key = self._frame_key(frame, observations)
        if key == self._last_preview_key:
            return
        self._last_preview_key = key
        self._update_preview(frame, observations, None)

    def _update_preview(self, frame: Any, observations: list[Any], proposed: Any = None) -> None:
        if frame is None:
            return
        try:
            annotated = annotate_frame(frame.image, observations, proposed)
            rgb = np.ascontiguousarray(cv2.cvtColor(annotated, cv2.COLOR_BGR2RGB))
            height, width = rgb.shape[:2]
            image = QImage(rgb.data, width, height, int(rgb.strides[0]), QImage.Format.Format_RGB888).copy()
            pixmap = QPixmap.fromImage(image)
            target_w = max(120, self.preview_label.width() - 4)
            target_h = max(90, self.preview_label.height() - 4)
            self.preview_label.setPixmap(
                pixmap.scaled(
                    QSize(target_w, target_h),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        except Exception:
            logger.exception("failed to update vision preview")

    # ------------------------------------------------------------------ status and controls
    def _update_status(self) -> None:
        mode = self._current_mode()
        self.mode_info_label.setText(f"Режим: {MODE_TITLES.get(mode, mode)}")
        self._update_templates_info()
        if mode == "live_vision" or self._live_session is not None:
            running = self._live_session is not None
            snapshot = self._live_snapshot
            if running and self._live_error is None:
                self.status_label.setText("Live Vision: наблюдение (команды управления не отправляются)")
                self.capture_state_label.setText("Захват: активен")
                self.backend_state_label.setText("Backend: работает (Live Vision)")
                obs = snapshot.observations if snapshot else []
                proposed = snapshot.proposed if snapshot else None
                frames = snapshot.frame_index if snapshot else 0
                target_text = (
                    f"{proposed.token_type} p={proposed.priority}" if proposed is not None else "—"
                )
                self.stats_label.setText(
                    f"Кадров: {frames}  ·  Найдено объектов: {len(obs)}  ·  Предлагаемая цель: {target_text}  ·  "
                    "Реальный ввод: НЕ отправляется  ·  Ошибок: 0"
                )
            elif self._live_error:
                self.status_label.setText("Live Vision: ошибка")
                self.capture_state_label.setText("Захват: ошибка")
                self.backend_state_label.setText(f"Backend: ошибка — {self._live_error}")
                self.stats_label.setText(
                    f"Live Vision недоступен: {self._live_error}  ·  Реальный ввод: НЕ отправлялся"
                )
            else:
                self.status_label.setText("Live Vision: остановлено")
                self.capture_state_label.setText("Захват: неактивен")
                self.backend_state_label.setText("Backend: готов")
                self.stats_label.setText(
                    "Live Vision: нажмите «Старт» для захвата выбранного окна/области. "
                    "Команды управления не отправляются."
                )
            return

        if self.engine is None:
            self.status_label.setText(f"Ожидание (IDLE) — {MODE_TITLES.get(mode, mode)}")
            self.capture_state_label.setText("Захват: неактивен")
            self.backend_state_label.setText("Backend: готов")
            self.mode_info_label.setText(f"Режим: {MODE_TITLES.get(mode, mode)}")
            self.route_info_label.setText("Маршрут: —")
            self.target_info_label.setText("Текущая цель: —")
            self.stats_label.setText(
                "Подтверждено: 0  ·  Не подтверждено: 0  ·  Попыток сбора: 0  ·  Ошибок: 0  ·  Паузы: 0"
            )
            return

        state = self.engine.state
        stats = self.engine.stats.snapshot()
        label = STATE_LABELS.get(state, state.value)
        self.status_label.setText(f"Состояние: {label} ({state.value})")
        if self._start_pending:
            self.capture_state_label.setText("Захват: запуск…")
            self.backend_state_label.setText("Backend: запускается…")
        elif self._waiting_focus:
            self.capture_state_label.setText("Захват: ожидание фокуса окна игры")
        elif state in ACTIVE_STATES:
            self.capture_state_label.setText("Захват: активен")
        elif state == SessionState.PAUSED:
            self.capture_state_label.setText("Захват: пауза")
        elif state == SessionState.RECOVERING:
            self.capture_state_label.setText("Захват: восстановление")
        elif self._backend_error:
            self.capture_state_label.setText("Захват: остановлен")
        else:
            self.capture_state_label.setText("Захват: остановлен")
        if self._backend_error:
            self.backend_state_label.setText(f"Backend: ошибка — {self._backend_error}")
        elif state in ACTIVE_STATES or state in (SessionState.PAUSED, SessionState.RECOVERING):
            self.backend_state_label.setText("Backend: работает")
        elif self._start_pending:
            self.backend_state_label.setText("Backend: запускается…")
        else:
            self.backend_state_label.setText("Backend: готов" if state != SessionState.STOPPED else "Backend: остановлен")
        self.stats_label.setText(
            "Подтверждено: {c}  ·  Не подтверждено: {u}  ·  Попыток сбора: {a}  ·  Ошибок: {e}  ·  Пауз: {p}".format(
                c=stats["confirmed_collections"],
                u=stats["unconfirmed_collections"],
                a=stats["collect_attempts"],
                e=stats["errors"],
                p=stats["pauses"],
            )
        )

    def _config_controls_enabled(self) -> bool:
        if self._closing:
            return False
        if self._live_session is not None:
            return False
        if self._start_pending:
            return False
        if self.engine is not None:
            return self.engine.state in (SessionState.IDLE, SessionState.STOPPED)
        return True

    def _live_running(self) -> bool:
        return self._live_session is not None

    def _update_controls(self) -> None:
        mode = self._current_mode()
        config_enabled = self._config_controls_enabled()
        for widget in (
            self.profile_combo,
            self.mode_combo,
            self.field_combo,
            self.cannon_check,
            self.token_table,
            self.threshold_spin,
            self.save_profile_button,
            self.save_as_button,
        ):
            widget.setEnabled(config_enabled)
        window_enabled = config_enabled and mode in ("live_vision", "real")
        self.window_combo.setEnabled(window_enabled)
        self.refresh_windows_button.setEnabled(window_enabled)
        self.region_edit.setEnabled(window_enabled)
        replay_enabled = config_enabled and mode == "replay"
        self.frames_edit.setEnabled(replay_enabled)
        self.browse_frames_button.setEnabled(replay_enabled)
        self.real_consent_check.setVisible(mode == "real")
        self.real_consent_check.setEnabled(config_enabled and mode == "real")

        if self._live_running():
            self.start_button.setEnabled(False)
            self.pause_button.setEnabled(False)
            self.resume_button.setEnabled(False)
            self.stop_button.setEnabled(True)
            self.emergency_button.setEnabled(True)
            return
        if self.engine is None:
            self.start_button.setEnabled(config_enabled)
            self.pause_button.setEnabled(False)
            self.resume_button.setEnabled(False)
            self.stop_button.setEnabled(False)
            self.emergency_button.setEnabled(False)
            return
        state = self.engine.state
        idle_or_stopped = state in (SessionState.IDLE, SessionState.STOPPED) and not self._start_pending
        self.start_button.setEnabled(idle_or_stopped and config_enabled)
        self.pause_button.setEnabled(state in ACTIVE_STATES)
        self.resume_button.setEnabled(state == SessionState.PAUSED)
        self.stop_button.setEnabled(state in ACTIVE_STATES or state in (SessionState.PAUSED, SessionState.RECOVERING))
        self.emergency_button.setEnabled(state in ACTIVE_STATES or state in (SessionState.PAUSED, SessionState.RECOVERING))

    # ------------------------------------------------------------------ journal and shutdown
    def _append_journal(self, text: str) -> None:
        view = getattr(self, "journal_view", None)
        if view is not None:
            view.appendPlainText(text)

    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._closing = True
        self._shutdown_done = True
        try:
            timer = getattr(self, "_preview_timer", None)
            if timer is not None:
                timer.stop()
        except Exception:
            pass
        self._dispose_live()
        self._dispose_bundle()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)


__all__ = ["MainWindow", "MODE_HINTS", "MODE_TITLES", "STATE_LABELS"]
