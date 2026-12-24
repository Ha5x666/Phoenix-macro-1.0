"""Minimal single-window PySide6 GUI (no game logic lives here)."""

from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QObject, Qt, QSize, Signal
from PySide6.QtGui import QCloseEvent, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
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

from config.catalog import Catalog
from config.models import ConfigError, Profile, TokenSetting, normalize_profile, validate_profile
from config.profile_store import ProfileStore
from engine.events import EngineEvent, EventKind
from engine.runtime import RuntimeBundle
from engine.states import ACTIVE_STATES, SessionState
from vision.annotate import annotate_frame

logger = logging.getLogger("phoenix.ui")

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


class _EngineEventBridge(QObject):
    """Marshals engine events from the worker thread into the Qt GUI thread."""

    event_received = Signal(object)


class MainWindow(QMainWindow):
    def __init__(
        self,
        catalog: Catalog,
        bundle: RuntimeBundle,
        profiles_dir: str | Path,
        initial_profile: Profile | None = None,
    ) -> None:
        super().__init__()
        self.catalog = catalog
        self.bundle = bundle
        self.engine = bundle.engine
        self.runner = bundle.runner
        self.profiles_dir = Path(profiles_dir)
        self._store = ProfileStore(self.profiles_dir, catalog)
        self._base_profile = (initial_profile or catalog.default_profile()).copy()
        self._shutdown_done = False
        self._closing = False

        self.setWindowTitle("Phoenix / Bees Farm Macro — MVP")
        self.resize(1180, 760)

        self._enabled_checks: dict[str, QCheckBox] = {}
        self._priority_spins: dict[str, QSpinBox] = {}
        self._build_ui()
        self._apply_profile_to_widgets(self._base_profile)

        self._bridge = _EngineEventBridge(self)
        self._bridge.event_received.connect(self._on_engine_event)
        self.engine.add_listener(self._bridge.event_received.emit)

        self._append_journal("GUI готов. Выберите поле и профиль, затем нажмите «Старт».")
        self._update_status()
        self._update_controls()

    # ------------------------------------------------------------------ UI construction
    def _build_ui(self) -> None:
        root = QWidget(self)
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)

        splitter = QSplitter(Qt.Orientation.Horizontal, root)
        outer.addWidget(splitter)

        # ---------------- left panel: configuration
        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)

        field_group = QGroupBox("Поле и перемещение", left)
        field_layout = QVBoxLayout(field_group)
        field_row = QHBoxLayout()
        field_row.addWidget(QLabel("Целевое поле:", field_group))
        self.field_combo = QComboBox(field_group)
        for field_id in self.catalog.field_order:
            field = self.catalog.fields[field_id]
            self.field_combo.addItem(field.name, field_id)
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
            category_item = QTableWidgetItem(definition.category)
            self.token_table.setItem(row, 0, name_item)
            self.token_table.setItem(row, 1, category_item)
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

        profile_row = QHBoxLayout()
        self.save_profile_button = QPushButton("Сохранить профиль", left)
        self.load_profile_button = QPushButton("Загрузить профиль", left)
        self.save_profile_button.clicked.connect(self._save_profile_dialog)
        self.load_profile_button.clicked.connect(self._load_profile_dialog)
        profile_row.addWidget(self.save_profile_button)
        profile_row.addWidget(self.load_profile_button)
        left_layout.addLayout(profile_row)

        # ---------------- right panel: control, status, preview, log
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
        self.start_button.clicked.connect(self._start_clicked)
        self.pause_button.clicked.connect(self._pause_clicked)
        self.resume_button.clicked.connect(self._resume_clicked)
        self.stop_button.clicked.connect(self._stop_clicked)
        self.emergency_button.clicked.connect(self._emergency_clicked)

        self.status_label = QLabel(right)
        font = self.status_label.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 1)
        self.status_label.setFont(font)
        right_layout.addWidget(self.status_label)

        self.stats_label = QLabel(right)
        right_layout.addWidget(self.stats_label)

        preview_group = QGroupBox("Предпросмотр Computer Vision", right)
        preview_layout = QVBoxLayout(preview_group)
        self.preview_label = QLabel("Предпросмотр появится при обнаружении объектов", preview_group)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(320, 180)
        self.preview_label.setMaximumHeight(230)
        self.preview_label.setStyleSheet("background-color: #111; color: #bbb;")
        preview_layout.addWidget(self.preview_label)
        right_layout.addWidget(preview_group)

        objects_group = QGroupBox("Обнаруженные объекты", right)
        objects_layout = QVBoxLayout(objects_group)
        self.objects_list = QListWidget(objects_group)
        self.objects_list.setMaximumHeight(100)
        objects_layout.addWidget(self.objects_list)
        right_layout.addWidget(objects_group)

        log_group = QGroupBox("Журнал событий и ошибок", right)
        log_layout = QVBoxLayout(log_group)
        self.journal_view = QPlainTextEdit(log_group)
        self.journal_view.setReadOnly(True)
        self.journal_view.setMaximumBlockCount(800)
        log_layout.addWidget(self.journal_view)
        right_layout.addWidget(log_group, 1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([480, 700])

    # ------------------------------------------------------------------ profile/widget binding
    def _apply_profile_to_widgets(self, profile: Profile) -> None:
        index = self.field_combo.findData(profile.field_id)
        if index >= 0:
            self.field_combo.setCurrentIndex(index)
        self.cannon_check.setChecked(profile.cannon_enabled)
        settings = profile.token_map()
        for token_id in self.catalog.token_order:
            setting = settings.get(token_id)
            if setting is None:
                setting = TokenSetting(token_id, True, 50)
            self._enabled_checks[token_id].setChecked(setting.enabled)
            self._priority_spins[token_id].setValue(setting.priority)
        self._base_profile = profile.copy()

    def _profile_from_ui(self) -> Profile:
        profile = self._base_profile.copy()
        profile.field_id = str(self.field_combo.currentData())
        profile.cannon_enabled = self.cannon_check.isChecked()
        profile.tokens = [
            TokenSetting(
                token_id,
                self._enabled_checks[token_id].isChecked(),
                int(self._priority_spins[token_id].value()),
            )
            for token_id in self.catalog.token_order
        ]
        return validate_profile(normalize_profile(profile, self.catalog), self.catalog)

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
        self._append_journal(f"Профиль сохранён: {saved}")
        return True

    def _load_profile_from(self, path: str | Path) -> bool:
        try:
            loaded = self._store.load_file(Path(path))
        except (ConfigError, OSError, ValueError) as exc:
            self._show_error("Ошибка загрузки профиля", str(exc))
            return False
        self._apply_profile_to_widgets(loaded)
        self._append_journal(f"Профиль загружен: {path}")
        return True

    def _save_profile_dialog(self) -> None:
        default = self.profiles_dir / f"{self._base_profile.name}.json"
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить профиль", str(default), "JSON (*.json)")
        if path:
            self._save_profile_to(path)

    def _load_profile_dialog(self) -> None:
        start_dir = str(self.profiles_dir if self.profiles_dir.exists() else Path.cwd())
        path, _ = QFileDialog.getOpenFileName(self, "Загрузить профиль", start_dir, "JSON (*.json)")
        if path:
            self._load_profile_from(path)

    # ------------------------------------------------------------------ engine event handling (GUI thread)
    def _on_engine_event(self, event: EngineEvent) -> None:
        if self._closing:
            return
        self._append_journal(f"[{event.timestamp:8.3f}] {event.state:10s} {event.kind}: {event.message}")
        if event.kind == EventKind.TARGETS_OBSERVED:
            observations = event.data.get("observations", [])
            self.objects_list.clear()
            for item in observations:
                center = item.get("center", [0.0, 0.0])
                self.objects_list.addItem(
                    f"{item.get('token_type')}  conf={item.get('confidence', 0.0):.2f}  "
                    f"center=({center[0]:.0f}, {center[1]:.0f})"
                )
            self._update_preview()
        if event.kind in (
            EventKind.STATE_CHANGED,
            EventKind.FAULT,
            EventKind.STOPPED,
            EventKind.PAUSED,
            EventKind.RESUMED,
            EventKind.COLLECT_CONFIRMED,
            EventKind.COLLECT_UNCONFIRMED,
        ):
            self._update_status()
        self._update_controls()

    def _append_journal(self, text: str) -> None:
        self.journal_view.appendPlainText(text)

    def _update_status(self) -> None:
        state = self.engine.state
        label = STATE_LABELS.get(state, state.value)
        self.status_label.setText(f"Состояние: {label} ({state.value})")
        stats = self.engine.stats.snapshot()
        self.stats_label.setText(
            "Подтверждено: {c}  ·  Не подтверждено: {u}  ·  Попыток сбора: {a}  ·  "
            "Ошибок: {e}  ·  Пауз: {p}".format(
                c=stats["confirmed_collections"],
                u=stats["unconfirmed_collections"],
                a=stats["collect_attempts"],
                e=stats["errors"],
                p=stats["pauses"],
            )
        )

    def _update_controls(self) -> None:
        state = self.engine.state
        idle_or_stopped = state in (SessionState.IDLE, SessionState.STOPPED)
        for widget in (
            self.field_combo,
            self.cannon_check,
            self.token_table,
            self.save_profile_button,
            self.load_profile_button,
        ):
            widget.setEnabled(idle_or_stopped)
        self.start_button.setEnabled(idle_or_stopped)
        self.pause_button.setEnabled(state in ACTIVE_STATES)
        self.resume_button.setEnabled(state == SessionState.PAUSED)
        self.stop_button.setEnabled(
            state in ACTIVE_STATES or state in (SessionState.PAUSED, SessionState.RECOVERING)
        )
        self.emergency_button.setEnabled(
            state in ACTIVE_STATES or state in (SessionState.PAUSED, SessionState.RECOVERING)
        )

    def _update_preview(self) -> None:
        frame = self.engine.last_frame
        if frame is None:
            return
        try:
            annotated = annotate_frame(frame.image, self.engine.last_observations)
            rgb = cv2.cvtColor(annotated, cv2.COLOR_BGR2RGB)
            rgb = np.ascontiguousarray(rgb)
            height, width = rgb.shape[:2]
            image = QImage(rgb.data, width, height, int(rgb.strides[0]), QImage.Format.Format_RGB888).copy()
            pixmap = QPixmap.fromImage(image)
            target_w = max(100, self.preview_label.width() - 4)
            target_h = max(80, self.preview_label.height() - 4)
            self.preview_label.setPixmap(
                pixmap.scaled(
                    QSize(target_w, target_h),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        except Exception:
            logger.exception("failed to update vision preview")

    # ------------------------------------------------------------------ button handlers
    def _start_clicked(self) -> None:
        try:
            profile = self._profile_from_ui()
        except ConfigError as exc:
            self._show_error("Ошибка конфигурации", str(exc))
            return
        self._base_profile = profile.copy()
        self._append_journal(f"Запуск сессии: поле={profile.field_id}, пушка={profile.cannon_enabled}")
        self.start_button.setEnabled(False)
        try:
            self.runner.start(profile)
        except Exception as exc:
            self._show_error("Ошибка запуска", str(exc))
            self._update_controls()

    def _pause_clicked(self) -> None:
        self.runner.pause()

    def _resume_clicked(self) -> None:
        self.runner.resume()

    def _stop_clicked(self) -> None:
        self.runner.stop()

    def _emergency_clicked(self) -> None:
        self._append_journal("Нажата аварийная остановка.")
        self.runner.emergency_stop("gui_emergency_stop")

    def _show_error(self, title: str, message: str) -> None:
        self._append_journal(f"ОШИБКА — {title}: {message}")
        QMessageBox.warning(self, title, message)

    # ------------------------------------------------------------------ shutdown
    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._closing = True
        self._shutdown_done = True
        try:
            self.engine.remove_listener(self._bridge.event_received.emit)
        except Exception:
            pass
        try:
            self.bundle.close()
        except Exception:
            logger.exception("error while closing runtime bundle")

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)


__all__ = ["MainWindow", "STATE_LABELS"]
