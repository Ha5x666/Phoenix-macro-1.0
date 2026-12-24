"""Minimal PySide6 GUI for Phoenix Macro (no game logic lives here)."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from capture.focus import create_focus_monitor
from capture.windows import WindowInfo, format_region, list_windows
from config import paths
from config.catalog import Catalog
from config.diagnostics import (
    EnvironmentReport,
    build_environment_report,
    save_language,
)
from config.models import (
    ConfigError,
    MovementSettings,
    Profile,
    TokenSetting,
    normalize_profile,
    validate_profile,
)
from config.profile_store import ProfileStore
from controller.diagnostics import ControllerDiagnostics, DiagnosticResult
from controller.simulated import SimulatedController
from engine.events import EngineEvent, EventKind
from engine.live_vision import LiveVisionSession, LiveVisionSnapshot
from engine.preflight import PreflightCheck, RealModeReadiness, check_real_mode_readiness
from engine.runtime import RuntimeBundle, RuntimeOptions
from engine.states import ACTIVE_STATES, SessionState
from i18n import DEFAULT_LOCALE, Translator, locale_display_name
from navigation.calibration import build_calibration_report, format_calibration_report
from telemetry.export import (
    default_diagnostics_dir,
    default_export_path,
    export_diagnostics_bundle,
)
from ui.notifications import DetectionNotifier
from ui.overlay import OverlayItem, OverlayWindow, overlay_support
from ui.preview import PreviewLabel
from vision.annotate import annotate_frame
from vision.annotation import AnnotationSession
from vision.diagnostics import DiagnosticRecorder, save_frame_snapshot

logger = logging.getLogger("phoenix.ui")

RuntimeFactory = Callable[[RuntimeOptions, Profile], RuntimeBundle]
LiveVisionFactory = Callable[[Profile, RuntimeOptions, Callable[[LiveVisionSnapshot], None], Callable[[str, str], None]], LiveVisionSession]


class _GuiBridge(QObject):
    """Marshals worker-thread callbacks into the Qt GUI thread."""

    engine_event = Signal(object)
    live_snapshot = Signal(object, object)
    live_error = Signal(object, str, str)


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
        translator: Translator | None = None,
    ) -> None:
        super().__init__()
        self.loc = translator or Translator(DEFAULT_LOCALE)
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
        self._mode = initial_mode if initial_mode in ("simulate", "replay", "live_vision", "real") else "simulate"

        self.bundle: RuntimeBundle | None = None
        self.engine: Any = None
        self.runner: Any = None
        self._engine_listener: Any = None
        self._start_pending = False
        self._live_session: LiveVisionSession | None = None
        self._live_error: tuple[str, str] | None = None
        self._live_snapshot: LiveVisionSnapshot | None = None
        self._waiting_focus = False
        self._backend_error: str | None = None
        self._shutdown_done = False
        self._closing = False
        self._updating_profile_combo = False
        self._updating_language_combo = False
        self._last_preview_key: tuple | None = None
        self._windows_by_title: dict[str, WindowInfo] = {}
        self._initial_region_text = (
            format_region(self._initial_options.region) if self._initial_options.region else ""
        )

        self._enabled_checks: dict[str, QCheckBox] = {}
        self._priority_spins: dict[str, QSpinBox] = {}
        self._real_readiness: RealModeReadiness | None = None
        self._diag_controller: Any = None
        self._diag_is_real = False
        self._controller_diagnostics: ControllerDiagnostics | None = None
        self._last_diag_result: DiagnosticResult | None = None
        self._last_diag_mode = "simulate"
        self._diag_recorder: DiagnosticRecorder | None = None
        self._journal_records: list[dict[str, Any]] = []
        self._last_controller_command: str | None = None
        self._last_movement_reason: str = "no_command"
        self._last_player_pos: tuple[float, float] | None = None
        self._last_target_display: str | None = None
        self._pending_start_at_field = False
        self._pending_single_target = False
        self._selected_object_index: int | None = None
        self._display_observations: list[Any] = []
        self._preview_frame: Any = None
        self._preview_observations: list[Any] = []
        self._preview_proposed: Any = None
        self._preview_lost: list[Any] = []
        self._overlay_window: OverlayWindow | None = None
        self._notifier = DetectionNotifier(enabled=True, min_interval_s=2.0)
        self._annotation_session: AnnotationSession | None = None
        self._annotation_frame: Any = None
        self._pending_manual_token: str | None = None
        self._overlay_error = ""
        self._updating_filter_combo = False

        self._bridge = _GuiBridge(self)
        self._bridge.engine_event.connect(self._on_engine_event)
        self._live_token = None
        self._bridge.live_snapshot.connect(self._receive_snapshot)
        self._bridge.live_error.connect(self._receive_error)

        self.setMinimumSize(1120, 720)
        self.resize(1240, 820)
        self._build_ui()
        self._set_mode_combo(self._mode)
        self._refresh_profile_combo(self._base_profile.name)
        self._apply_profile_to_widgets(self._base_profile)
        self._refresh_windows(select_title=self._initial_options.window_title or "Roblox")
        self._apply_initial_options()
        self._retranslate_ui()
        self._connect_dynamic_signals()
        self._mode_changed()
        self._environment_report = environment_report or self._safe_environment_report()
        self._log_startup_info()
        self._update_status()
        self._update_controls()

        self._diag_timer = QTimer(self)
        self._diag_timer.setInterval(20)
        self._diag_timer.timeout.connect(self._tick_controller_diag)

        self._preview_timer = QTimer(self)
        self._preview_timer.setInterval(200)
        self._preview_timer.timeout.connect(self._tick_preview)
        self._preview_timer.timeout.connect(self._update_overlay_status)
        self._preview_timer.timeout.connect(self._update_capture_wait)
        self._preview_timer.start()

    # ------------------------------------------------------------------ construction
    def _build_ui(self) -> None:
        root = QWidget(self)
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        splitter = QSplitter(Qt.Orientation.Horizontal, root)
        outer.addWidget(splitter)

        # ======================= left panel: configuration
        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)

        self.profile_group = QGroupBox(left)
        profile_layout = QGridLayout(self.profile_group)
        self.profile_label = QLabel(self.profile_group)
        profile_layout.addWidget(self.profile_label, 0, 0)
        self.profile_combo = QComboBox(self.profile_group)
        self.profile_combo.setMinimumWidth(170)
        profile_layout.addWidget(self.profile_combo, 0, 1)
        self.save_profile_button = QPushButton(self.profile_group)
        self.save_as_button = QPushButton(self.profile_group)
        profile_layout.addWidget(self.save_profile_button, 0, 2)
        profile_layout.addWidget(self.save_as_button, 0, 3)

        self.mode_label = QLabel(self.profile_group)
        profile_layout.addWidget(self.mode_label, 1, 0)
        self.mode_combo = QComboBox(self.profile_group)
        for key in ("simulate", "replay", "live_vision", "real"):
            self.mode_combo.addItem("", key)
        profile_layout.addWidget(self.mode_combo, 1, 1, 1, 3)

        self.language_label = QLabel(self.profile_group)
        profile_layout.addWidget(self.language_label, 2, 0)
        self.language_combo = QComboBox(self.profile_group)
        self.language_combo.addItem("Русский (ru_RU)", "ru_RU")
        self.language_combo.addItem("English (en_US)", "en_US")
        profile_layout.addWidget(self.language_combo, 2, 1, 1, 3)

        self.mode_hint_label = QLabel(self.profile_group)
        self.mode_hint_label.setWordWrap(True)
        profile_layout.addWidget(self.mode_hint_label, 3, 0, 1, 4)

        self.window_title_label = QLabel(self.profile_group)
        profile_layout.addWidget(self.window_title_label, 4, 0)
        self.window_combo = QComboBox(self.profile_group)
        self.window_combo.setEditable(True)
        self.window_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        profile_layout.addWidget(self.window_combo, 4, 1, 1, 2)
        self.refresh_windows_button = QPushButton(self.profile_group)
        profile_layout.addWidget(self.refresh_windows_button, 4, 3)

        self.region_label = QLabel(self.profile_group)
        profile_layout.addWidget(self.region_label, 5, 0)
        self.region_edit = QLineEdit(self.profile_group)
        profile_layout.addWidget(self.region_edit, 5, 1, 1, 3)

        self.frames_label = QLabel(self.profile_group)
        profile_layout.addWidget(self.frames_label, 6, 0)
        self.frames_edit = QLineEdit(self.profile_group)
        profile_layout.addWidget(self.frames_edit, 6, 1, 1, 2)
        self.browse_frames_button = QPushButton(self.profile_group)
        profile_layout.addWidget(self.browse_frames_button, 6, 3)

        self.real_consent_check = QCheckBox(self.profile_group)
        profile_layout.addWidget(self.real_consent_check, 7, 0, 1, 4)

        self.real_readiness_label = QLabel(self.profile_group)
        self.real_readiness_label.setWordWrap(True)
        self.real_readiness_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        profile_layout.addWidget(self.real_readiness_label, 8, 0, 1, 3)
        self.real_check_button = QPushButton(self.profile_group)
        profile_layout.addWidget(self.real_check_button, 8, 3)

        self.threshold_label = QLabel(self.profile_group)
        self.threshold_spin = QDoubleSpinBox(self.profile_group)
        self.threshold_spin.setRange(0.50, 1.00)
        self.threshold_spin.setSingleStep(0.01)
        self.threshold_spin.setDecimals(2)
        self.threshold_spin.setValue(self._base_profile.confidence_threshold)
        self.threshold_hint_label = QLabel(self.profile_group)
        left_layout.addWidget(self.profile_group)

        self.field_group = QGroupBox(left)
        field_layout = QVBoxLayout(self.field_group)
        field_row = QHBoxLayout()
        self.target_field_label = QLabel(self.field_group)
        field_row.addWidget(self.target_field_label)
        self.field_combo = QComboBox(self.field_group)
        for field_id in self.catalog.field_order:
            self.field_combo.addItem("", field_id)
        field_row.addWidget(self.field_combo, 1)
        field_layout.addLayout(field_row)
        self.cannon_check = QCheckBox(self.field_group)
        field_layout.addWidget(self.cannon_check)
        left_layout.addWidget(self.field_group)

        self.calibration_group = QGroupBox(left)
        calibration_layout = QGridLayout(self.calibration_group)
        self.player_anchor_label = QLabel(self.calibration_group)
        calibration_layout.addWidget(self.player_anchor_label, 0, 0)
        self.player_anchor_edit = QLineEdit(self.calibration_group)
        calibration_layout.addWidget(self.player_anchor_edit, 0, 1)
        self.detection_roi_label = QLabel(self.calibration_group)
        calibration_layout.addWidget(self.detection_roi_label, 1, 0)
        self.roi_edit = QLineEdit(self.calibration_group)
        calibration_layout.addWidget(self.roi_edit, 1, 1)
        self.apply_calibration_button = QPushButton(self.calibration_group)
        self.movement_test_button = QPushButton(self.calibration_group)
        self.single_collect_button = QPushButton(self.calibration_group)
        self.gather_field_button = QPushButton(self.calibration_group)
        self.camera_calibration_button = QPushButton(self.calibration_group)
        self.route_calibration_button = QPushButton(self.calibration_group)
        calibration_layout.addWidget(self.apply_calibration_button, 2, 0)
        calibration_layout.addWidget(self.movement_test_button, 2, 1)
        calibration_layout.addWidget(self.single_collect_button, 3, 0)
        calibration_layout.addWidget(self.gather_field_button, 3, 1)
        calibration_layout.addWidget(self.camera_calibration_button, 4, 0)
        calibration_layout.addWidget(self.route_calibration_button, 4, 1)
        self.calibration_status_label = QLabel(self.calibration_group)
        self.calibration_status_label.setWordWrap(True)
        calibration_layout.addWidget(self.calibration_status_label, 5, 0, 1, 2)
        left_layout.addWidget(self.calibration_group)

        self.controller_diag_group = QGroupBox(left)
        diag_layout = QVBoxLayout(self.controller_diag_group)
        self.controller_diag_hint_label = QLabel(self.controller_diag_group)
        self.controller_diag_hint_label.setWordWrap(True)
        diag_layout.addWidget(self.controller_diag_hint_label)
        diag_grid = QGridLayout()
        self.diag_forward_button = QPushButton(self.controller_diag_group)
        self.diag_back_button = QPushButton(self.controller_diag_group)
        self.diag_left_button = QPushButton(self.controller_diag_group)
        self.diag_right_button = QPushButton(self.controller_diag_group)
        self.diag_stop_button = QPushButton(self.controller_diag_group)
        self.diag_camera_left_button = QPushButton(self.controller_diag_group)
        self.diag_camera_right_button = QPushButton(self.controller_diag_group)
        self.diag_release_button = QPushButton(self.controller_diag_group)
        self.diag_sequence_button = QPushButton(self.controller_diag_group)
        self._diag_action_buttons = {
            "forward": self.diag_forward_button,
            "back": self.diag_back_button,
            "left": self.diag_left_button,
            "right": self.diag_right_button,
            "stop": self.diag_stop_button,
            "camera_left": self.diag_camera_left_button,
            "camera_right": self.diag_camera_right_button,
            "sequence": self.diag_sequence_button,
        }
        diag_grid.addWidget(self.diag_forward_button, 0, 0)
        diag_grid.addWidget(self.diag_back_button, 0, 1)
        diag_grid.addWidget(self.diag_left_button, 0, 2)
        diag_grid.addWidget(self.diag_right_button, 0, 3)
        diag_grid.addWidget(self.diag_stop_button, 1, 0)
        diag_grid.addWidget(self.diag_camera_left_button, 1, 1)
        diag_grid.addWidget(self.diag_camera_right_button, 1, 2)
        diag_grid.addWidget(self.diag_release_button, 1, 3)
        diag_grid.addWidget(self.diag_sequence_button, 2, 0, 1, 4)
        diag_layout.addLayout(diag_grid)
        self.controller_diag_label = QLabel(self.controller_diag_group)
        self.controller_diag_label.setWordWrap(True)
        diag_layout.addWidget(self.controller_diag_label)
        left_layout.addWidget(self.controller_diag_group)

        self.tokens_group = QGroupBox(left)
        tokens_layout = QVBoxLayout(self.tokens_group)
        self.token_table = QTableWidget(len(self.catalog.token_order), 4, self.tokens_group)
        self.token_table.verticalHeader().setVisible(False)
        self.token_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.token_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header = self.token_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.token_table.setColumnWidth(1, 130)
        for row, token_id in enumerate(self.catalog.token_order):
            definition = self.catalog.tokens[token_id]
            name_item = QTableWidgetItem("")
            name_item.setToolTip(f"{token_id} · {definition.asset_path}")
            self.token_table.setItem(row, 0, name_item)
            self.token_table.setItem(row, 1, QTableWidgetItem(""))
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
        left_layout.addWidget(self.tokens_group, 1)

        # ======================= right panel
        right = QWidget(splitter)
        right_layout = QVBoxLayout(right)

        self.actions_widget = QWidget(right)
        buttons = QHBoxLayout(self.actions_widget)
        buttons.setContentsMargins(0, 0, 0, 0)
        self.live_vision_button = QPushButton(self.actions_widget)
        self.start_button = QPushButton(self.actions_widget)
        self.pause_button = QPushButton(self.actions_widget)
        self.resume_button = QPushButton(self.actions_widget)
        self.stop_button = QPushButton(self.actions_widget)
        self.emergency_button = QPushButton(self.actions_widget)
        self.emergency_button.setStyleSheet("QPushButton { color: #b00020; font-weight: bold; }")
        for button in (
            self.live_vision_button,
            self.start_button,
            self.pause_button,
            self.resume_button,
            self.stop_button,
            self.emergency_button,
        ):
            buttons.addWidget(button)
        right_layout.addWidget(self.actions_widget)

        self.state_group = QGroupBox(right)
        state_layout = QGridLayout(self.state_group)
        self.status_label = QLabel(self.state_group)
        self.status_label.setWordWrap(True)
        font = self.status_label.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 1)
        self.status_label.setFont(font)
        state_layout.addWidget(self.status_label, 0, 0, 1, 2)
        self.capture_state_label = QLabel(self.state_group)
        self.backend_state_label = QLabel(self.state_group)
        self.capture_state_label.setWordWrap(True)
        self.backend_state_label.setWordWrap(True)
        state_layout.addWidget(self.capture_state_label, 1, 0)
        state_layout.addWidget(self.backend_state_label, 1, 1)
        self.mode_info_label = QLabel(self.state_group)
        self.field_info_label = QLabel(self.state_group)
        self.route_info_label = QLabel(self.state_group)
        self.target_info_label = QLabel(self.state_group)
        for label in (self.mode_info_label, self.field_info_label, self.route_info_label, self.target_info_label):
            label.setWordWrap(True)
        state_layout.addWidget(self.mode_info_label, 2, 0)
        state_layout.addWidget(self.field_info_label, 2, 1)
        state_layout.addWidget(self.route_info_label, 3, 0)
        state_layout.addWidget(self.target_info_label, 3, 1)
        self.stats_label = QLabel(self.state_group)
        self.stats_label.setWordWrap(True)
        state_layout.addWidget(self.stats_label, 4, 0, 1, 2)
        self.templates_info_label = QLabel(self.state_group)
        self.templates_info_label.setWordWrap(True)
        state_layout.addWidget(self.templates_info_label, 5, 0, 1, 2)
        self.movement_status_label = QLabel(self.state_group)
        self.movement_status_label.setWordWrap(True)
        state_layout.addWidget(self.movement_status_label, 6, 0, 1, 2)
        right_layout.addWidget(self.state_group)

        self.preview_group = QGroupBox(right)
        preview_layout = QVBoxLayout(self.preview_group)
        preview_header = QHBoxLayout()
        self.preview_header_label = QLabel(self.preview_group)
        preview_header.addWidget(self.preview_header_label)
        preview_header.addStretch(1)
        self.objects_count_label = QLabel(self.preview_group)
        preview_header.addWidget(self.objects_count_label)
        preview_layout.addLayout(preview_header)
        self.diag_metrics_label = QLabel(self.preview_group)
        self.diag_metrics_label.setWordWrap(True)
        preview_layout.addWidget(self.diag_metrics_label)
        diag_controls = QHBoxLayout()
        self.save_frame_button = QPushButton(self.preview_group)
        self.record_diag_button = QPushButton(self.preview_group)
        self.save_diag_frames_check = QCheckBox(self.preview_group)
        diag_controls.addWidget(self.save_frame_button)
        diag_controls.addWidget(self.record_diag_button)
        diag_controls.addWidget(self.save_diag_frames_check)
        diag_controls.addStretch(1)
        preview_layout.addLayout(diag_controls)
        self.preview_label = PreviewLabel(self.preview_group)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(480, 300)
        self.preview_label.setStyleSheet("background-color: #111; color: #bbb;")
        self.source_label = QLabel(self.preview_group)
        self.source_label.setTextFormat(Qt.TextFormat.PlainText)
        self.source_label.setWordWrap(True)
        preview_layout.addWidget(self.source_label)
        preview_layout.addWidget(self.preview_label, 1)
        right_layout.addWidget(self.preview_group)

        self.objects_group = QGroupBox(right)
        objects_layout = QVBoxLayout(self.objects_group)
        self.objects_list = QListWidget(self.objects_group)
        self.objects_list.setMaximumHeight(150)
        objects_layout.addWidget(self.objects_list)
        self.object_detail_label = QLabel(self.objects_group)
        self.object_detail_label.setWordWrap(True)
        objects_layout.addWidget(self.object_detail_label)
        right_layout.addWidget(self.objects_group)

        self.log_group = QGroupBox(right)
        log_layout = QVBoxLayout(self.log_group)
        journal_controls = QHBoxLayout()
        self.copy_journal_button = QPushButton(self.log_group)
        self.clear_journal_button = QPushButton(self.log_group)
        self.export_diagnostics_button = QPushButton(self.log_group)
        journal_controls.addWidget(self.copy_journal_button)
        journal_controls.addWidget(self.clear_journal_button)
        journal_controls.addWidget(self.export_diagnostics_button)
        journal_controls.addStretch(1)
        log_layout.addLayout(journal_controls)
        self.journal_view = QPlainTextEdit(self.log_group)
        self.journal_view.setReadOnly(True)
        self.journal_view.setMaximumBlockCount(1000)
        log_layout.addWidget(self.journal_view)
        right_layout.addWidget(self.log_group, 1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([570, 720])

        # ----- CV-02 controls and tabbed layout
        self.cv_settings_group = QGroupBox(root)
        cv_settings_layout = QGridLayout(self.cv_settings_group)
        self.token_filter_label = QLabel(self.cv_settings_group)
        cv_settings_layout.addWidget(self.token_filter_label, 0, 0)
        self.token_filter_combo = QComboBox(self.cv_settings_group)
        cv_settings_layout.addWidget(self.token_filter_combo, 0, 1, 1, 3)
        cv_settings_layout.addWidget(self.threshold_label, 1, 0)
        cv_settings_layout.addWidget(self.threshold_spin, 1, 1)
        cv_settings_layout.addWidget(self.threshold_hint_label, 1, 2, 1, 2)
        self.overlay_check = QCheckBox(self.cv_settings_group)
        cv_settings_layout.addWidget(self.overlay_check, 2, 0, 1, 2)
        self.notifications_check = QCheckBox(self.cv_settings_group)
        self.notifications_check.setChecked(True)
        cv_settings_layout.addWidget(self.notifications_check, 2, 2)
        self.notify_filter_label = QLabel(self.cv_settings_group)
        cv_settings_layout.addWidget(self.notify_filter_label, 3, 0)
        self.notify_filter_combo = QComboBox(self.cv_settings_group)
        cv_settings_layout.addWidget(self.notify_filter_combo, 3, 1, 1, 2)
        self.overlay_status_label = QLabel(self.cv_settings_group)
        self.overlay_status_label.setWordWrap(True)
        cv_settings_layout.addWidget(self.overlay_status_label, 4, 0, 1, 4)
        self.cv_diagnostics_label = QLabel(self.cv_settings_group)
        self.cv_diagnostics_label.setWordWrap(True)
        cv_settings_layout.addWidget(self.cv_diagnostics_label, 5, 0, 1, 4)

        self.annotation_group = QGroupBox(root)
        annotation_layout = QVBoxLayout(self.annotation_group)
        annotation_buttons = QGridLayout()
        self.annotation_save_button = QPushButton(self.annotation_group)
        self.annotation_correct_button = QPushButton(self.annotation_group)
        self.annotation_false_button = QPushButton(self.annotation_group)
        self.annotation_relabel_button = QPushButton(self.annotation_group)
        self.annotation_add_button = QPushButton(self.annotation_group)
        self.annotation_save_json_button = QPushButton(self.annotation_group)
        annotation_buttons.addWidget(self.annotation_save_button, 0, 0)
        annotation_buttons.addWidget(self.annotation_correct_button, 0, 1)
        annotation_buttons.addWidget(self.annotation_false_button, 0, 2)
        annotation_buttons.addWidget(self.annotation_relabel_button, 1, 0)
        annotation_buttons.addWidget(self.annotation_add_button, 1, 1)
        annotation_buttons.addWidget(self.annotation_save_json_button, 1, 2)
        annotation_layout.addLayout(annotation_buttons)
        manual_row = QHBoxLayout()
        self.manual_token_label = QLabel(self.annotation_group)
        manual_row.addWidget(self.manual_token_label)
        self.manual_token_combo = QComboBox(self.annotation_group)
        manual_row.addWidget(self.manual_token_combo, 1)
        annotation_layout.addLayout(manual_row)
        self.annotation_status_label = QLabel(self.annotation_group)
        self.annotation_status_label.setWordWrap(True)
        annotation_layout.addWidget(self.annotation_status_label)

        self.notifications_label = QLabel(root)
        self.notifications_label.setWordWrap(True)
        self.notifications_label.setStyleSheet("QLabel { padding: 4px; background: #223; color: #fff; }")
        self.notifications_label.setVisible(False)

        self.detection_history_group = QGroupBox(root)
        history_layout = QVBoxLayout(self.detection_history_group)
        self.detection_history_list = QListWidget(self.detection_history_group)
        history_layout.addWidget(self.detection_history_list)

        self.preview_label.frameClicked.connect(self._on_preview_frame_clicked)
        self.preview_label.regionSelected.connect(self._on_manual_region_selected)
        self.objects_list.currentRowChanged.connect(self._on_object_selected)

        # Detach groups from the old two-column panels and place them in tabs.
        for layout in (left_layout, right_layout):
            for widget in (
                self.profile_group,
                self.field_group,
                self.calibration_group,
                self.controller_diag_group,
                self.tokens_group,
                self.state_group,
                self.preview_group,
                self.objects_group,
                self.log_group,
                self.actions_widget,
            ):
                index = layout.indexOf(widget)
                if index >= 0:
                    layout.takeAt(index)
        outer.removeWidget(splitter)
        splitter.setParent(None)
        splitter.hide()
        outer.addWidget(self.actions_widget)
        self.tabs = QTabWidget(root)
        outer.addWidget(self.tabs, 1)

        self.overview_tab = QWidget(self.tabs)
        overview_layout = QVBoxLayout(self.overview_tab)
        overview_layout.addWidget(self.notifications_label)
        overview_layout.addWidget(self.state_group)
        overview_layout.addStretch(1)

        self.vision_tab = QWidget(self.tabs)
        vision_layout = QHBoxLayout(self.vision_tab)
        vision_layout.addWidget(self.preview_group, 1)
        vision_settings = QScrollArea(self.vision_tab)
        vision_settings.setWidgetResizable(True)
        vision_settings.setMinimumWidth(350)
        vision_settings.setMaximumWidth(440)
        settings = QWidget()
        settings_layout = QVBoxLayout(settings)
        settings_layout.addWidget(self.cv_settings_group)
        settings_layout.addWidget(self.objects_group, 1)
        settings_layout.addWidget(self.annotation_group)
        vision_settings.setWidget(settings)
        vision_layout.addWidget(vision_settings)

        self.control_tab = QWidget(self.tabs)
        control_layout = QVBoxLayout(self.control_tab)
        control_layout.addWidget(self.calibration_group)
        control_layout.addWidget(self.controller_diag_group)
        control_layout.addStretch(1)

        self.farm_tab = QWidget(self.tabs)
        farm_layout = QVBoxLayout(self.farm_tab)
        farm_layout.addWidget(self.profile_group)
        farm_layout.addWidget(self.field_group)
        farm_layout.addWidget(self.tokens_group, 1)

        self.diagnostics_tab = QWidget(self.tabs)
        diagnostics_layout = QVBoxLayout(self.diagnostics_tab)
        diagnostics_layout.addWidget(self.log_group, 1)
        diagnostics_layout.addWidget(self.detection_history_group)

        for page in (self.overview_tab, self.vision_tab, self.control_tab, self.farm_tab, self.diagnostics_tab):
            self.tabs.addTab(page, "")
        self.tabs.setCurrentIndex(0)

    def _connect_dynamic_signals(self) -> None:
        self.live_vision_button.clicked.connect(self._start_live_from_toolbar)
        self.start_button.clicked.connect(self._start_clicked)
        self.pause_button.clicked.connect(self._pause_clicked)
        self.resume_button.clicked.connect(self._resume_clicked)
        self.stop_button.clicked.connect(self._stop_clicked)
        self.emergency_button.clicked.connect(self._emergency_clicked)
        self.save_profile_button.clicked.connect(self._save_profile_clicked)
        self.save_as_button.clicked.connect(self._save_profile_dialog)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_combo_changed)
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.language_combo.currentIndexChanged.connect(self._on_language_changed)
        self.window_combo.currentTextChanged.connect(self._on_window_title_changed)
        self.refresh_windows_button.clicked.connect(self._refresh_windows_clicked)
        self.browse_frames_button.clicked.connect(self._browse_frames_clicked)
        self.field_combo.currentIndexChanged.connect(self._on_field_changed)
        for check in self._enabled_checks.values():
            check.stateChanged.connect(self._on_token_settings_changed)
        # v0.2.2 diagnostics, readiness and controller actions
        self.real_consent_check.toggled.connect(self._on_real_input_changed)
        self.region_edit.textChanged.connect(self._on_real_input_changed)
        self.real_check_button.clicked.connect(self._check_real_readiness_clicked)
        for action, button in self._diag_action_buttons.items():
            button.clicked.connect(lambda _checked=False, selected=action: self._run_controller_diag(selected))
        self.diag_release_button.clicked.connect(self._release_controller_diag_clicked)
        self.save_frame_button.clicked.connect(self._save_frame_clicked)
        self.record_diag_button.clicked.connect(self._toggle_diag_recording)
        self.copy_journal_button.clicked.connect(self._copy_journal_clicked)
        self.clear_journal_button.clicked.connect(self._clear_journal_clicked)
        self.export_diagnostics_button.clicked.connect(self._export_diagnostics_clicked)
        self.token_filter_combo.currentIndexChanged.connect(self._on_token_filter_changed)
        self.overlay_check.toggled.connect(self._on_overlay_toggled)
        self.notifications_check.toggled.connect(self._update_notifier_settings)
        self.notify_filter_combo.currentIndexChanged.connect(self._update_notifier_settings)
        self.annotation_save_button.clicked.connect(self._annotation_save_frame_clicked)
        self.annotation_correct_button.clicked.connect(self._annotation_correct_clicked)
        self.annotation_false_button.clicked.connect(self._annotation_false_clicked)
        self.annotation_relabel_button.clicked.connect(self._annotation_relabel_clicked)
        self.annotation_add_button.clicked.connect(self._annotation_add_clicked)
        self.annotation_save_json_button.clicked.connect(self._annotation_save_json_clicked)
        self.apply_calibration_button.clicked.connect(self._apply_calibration_clicked)
        self.movement_test_button.clicked.connect(self._movement_test_clicked)
        self.single_collect_button.clicked.connect(self._single_collect_test_clicked)
        self.gather_field_button.clicked.connect(self._gather_field_clicked)
        self.camera_calibration_button.clicked.connect(self._camera_calibration_clicked)
        self.route_calibration_button.clicked.connect(self._route_calibration_clicked)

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
        loc = self.loc
        report = self._environment_report
        mode = self._current_mode()
        self._append_journal(loc.t("log.started"))
        self._append_journal(
            loc.t(
                "log.resources",
                templates=report.template_count,
                fields=report.field_count,
                path=report.assets_dir,
            )
        )
        missing_required = (
            ", ".join(loc.package_label(name) for name in report.missing_required)
            if report.missing_required
            else loc.t("log.none")
        )
        missing_optional = (
            ", ".join(loc.package_label(name) for name in report.missing_optional)
            if report.missing_optional
            else loc.t("log.none")
        )
        self._append_journal(
            loc.t(
                "log.dependencies",
                required=missing_required,
                optional=missing_optional,
            )
        )
        for limitation in report.localized_limitations(loc):
            self._append_journal(loc.t("log.limitation", text=limitation))
        self._append_journal(
            loc.t("log.profiles_logs", profiles=self.profiles_dir, logs=report.logs_dir)
        )
        if mode != "simulate":
            self._append_journal(loc.t("log.mode_selected", mode=loc.mode_title(mode)))

    # ------------------------------------------------------------------ localization
    def _retranslate_ui(self) -> None:
        loc = self.loc
        self.setWindowTitle(loc.t("app.window_title"))
        if hasattr(self, "tabs"):
            for index, key in enumerate(
                ("tab.overview", "tab.computer_vision", "tab.control", "tab.autofarm", "tab.diagnostics")
            ):
                self.tabs.setTabText(index, loc.t(key))
            self.cv_settings_group.setTitle(loc.t("group.cv_settings"))
            self.token_filter_label.setText(loc.t("label.token_filter"))
            self.token_filter_combo.setToolTip(loc.t("tooltip.token_filter"))
            self.overlay_check.setText(loc.t("checkbox.overlay"))
            self.overlay_check.setToolTip(loc.t("tooltip.overlay"))
            self.notifications_check.setText(loc.t("checkbox.notifications"))
            self.notify_filter_label.setText(loc.t("label.notify_filter"))
            self.annotation_group.setTitle(loc.t("group.annotation"))
            self.annotation_save_button.setText(loc.t("button.annotation_save_frame"))
            self.annotation_correct_button.setText(loc.t("button.annotation_correct"))
            self.annotation_false_button.setText(loc.t("button.annotation_false"))
            self.annotation_relabel_button.setText(loc.t("button.annotation_relabel"))
            self.annotation_add_button.setText(loc.t("button.annotation_add"))
            self.annotation_save_json_button.setText(loc.t("button.annotation_save_json"))
            self.manual_token_label.setText(loc.t("label.manual_token"))
            self.detection_history_group.setTitle(loc.t("group.detection_history"))
            self._refresh_token_filter_combos()
            self._update_annotation_status()
            self._update_overlay_status()
            self._update_object_detail()
            self._update_diag_metrics_raw()
        self.profile_group.setTitle(loc.t("group.profile_mode"))
        self.profile_label.setText(loc.t("label.profile"))
        self.save_profile_button.setText(loc.t("button.save"))
        self.save_profile_button.setToolTip(loc.t("tooltip.save_profile"))
        self.save_as_button.setText(loc.t("button.save_as"))
        self.mode_label.setText(loc.t("label.mode"))
        self.language_label.setText(loc.t("label.language"))
        self.language_combo.setToolTip(loc.t("tooltip.language"))
        self.window_title_label.setText(loc.t("label.window_title"))
        self.window_combo.setToolTip(loc.t("tooltip.window_combo"))
        self.refresh_windows_button.setText(loc.t("button.find_windows"))
        self.refresh_windows_button.setToolTip(loc.t("tooltip.find_windows"))
        self.region_label.setText(loc.t("label.region"))
        self.region_edit.setPlaceholderText(loc.t("placeholder.region"))
        self.frames_label.setText(loc.t("label.frames_dir"))
        self.frames_edit.setPlaceholderText(loc.t("placeholder.frames_dir"))
        self.browse_frames_button.setText(loc.t("button.browse"))
        self.real_consent_check.setText(loc.t("checkbox.real_consent"))
        self.real_consent_check.setToolTip(loc.t("tooltip.real_consent"))
        self.real_check_button.setText(loc.t("button.check_real_readiness"))
        self.real_check_button.setToolTip(loc.t("tooltip.check_real_readiness"))
        self.threshold_label.setText(loc.t("label.cv_threshold"))
        self.threshold_spin.setToolTip(loc.t("tooltip.threshold"))
        self.threshold_hint_label.setText(loc.t("hint.applies_next_run"))

        self.field_group.setTitle(loc.t("group.field_movement"))
        self.target_field_label.setText(loc.t("label.target_field"))
        self.cannon_check.setText(loc.t("checkbox.cannon"))
        self.tokens_group.setTitle(loc.t("group.tokens"))
        self.token_table.setHorizontalHeaderLabels(
            [loc.t("table.token"), loc.t("table.category"), loc.t("table.collect"), loc.t("table.priority")]
        )
        self.calibration_group.setTitle(loc.t("group.tests_calibration"))
        self.player_anchor_label.setText(loc.t("label.player_anchor"))
        self.player_anchor_edit.setToolTip(loc.t("tooltip.player_anchor"))
        self.player_anchor_edit.setPlaceholderText("0.50,0.62")
        self.detection_roi_label.setText(loc.t("label.detection_roi"))
        self.roi_edit.setToolTip(loc.t("tooltip.detection_roi"))
        self.roi_edit.setPlaceholderText("0,0,1,1")
        self.apply_calibration_button.setText(loc.t("button.apply_calibration"))
        self.movement_test_button.setText(loc.t("button.movement_test"))
        self.movement_test_button.setToolTip(loc.t("tooltip.movement_test"))
        self.single_collect_button.setText(loc.t("button.single_collect"))
        self.single_collect_button.setToolTip(loc.t("tooltip.single_collect"))
        self.gather_field_button.setText(loc.t("button.gather_field"))
        self.gather_field_button.setToolTip(loc.t("tooltip.gather_field"))
        self.camera_calibration_button.setText(loc.t("button.camera_calibration"))
        self.camera_calibration_button.setToolTip(loc.t("tooltip.camera_calibration"))
        self.route_calibration_button.setText(loc.t("button.route_calibration"))
        self.route_calibration_button.setToolTip(loc.t("tooltip.route_calibration"))
        self._update_calibration_label()
        self._update_movement_status_label()
        self.controller_diag_group.setTitle(loc.t("group.controller_diag"))
        self.controller_diag_hint_label.setText(loc.t("diag.hint"))
        self.diag_forward_button.setText(loc.t("diag.forward"))
        self.diag_back_button.setText(loc.t("diag.back"))
        self.diag_left_button.setText(loc.t("diag.left"))
        self.diag_right_button.setText(loc.t("diag.right"))
        self.diag_stop_button.setText(loc.t("diag.stop"))
        self.diag_camera_left_button.setText(loc.t("diag.camera_left"))
        self.diag_camera_right_button.setText(loc.t("diag.camera_right"))
        self.diag_release_button.setText(loc.t("diag.release"))
        self.diag_sequence_button.setText(loc.t("diag.sequence"))
        for button in (*self._diag_action_buttons.values(), self.diag_release_button):
            button.setToolTip(loc.t("diag.tooltip"))

        # Mode and field combo item texts keep internal ids in itemData.
        for index in range(self.mode_combo.count()):
            mode = str(self.mode_combo.itemData(index))
            self.mode_combo.setItemText(index, loc.mode_title(mode))
        self.mode_hint_label.setText(loc.mode_hint(self._current_mode()))

        for index in range(self.field_combo.count()):
            field_id = str(self.field_combo.itemData(index))
            fallback = self.catalog.fields[field_id].name if field_id in self.catalog.fields else field_id
            self.field_combo.setItemText(index, loc.field_name(field_id, fallback))

        # Token names/categories are display data only; ids stay in the profile.
        for row, token_id in enumerate(self.catalog.token_order):
            definition = self.catalog.tokens[token_id]
            name_item = self.token_table.item(row, 0)
            if name_item is not None:
                name_item.setText(loc.token_name(token_id))
                name_item.setToolTip(f"{token_id} · {definition.asset_path}")
            category_item = self.token_table.item(row, 1)
            if category_item is not None:
                category_item.setText(loc.category_name(definition.category))

        # Profile combo items keep the profile filename stem in itemData.
        for index in range(self.profile_combo.count()):
            name = self.profile_combo.itemData(index)
            if name:
                self.profile_combo.setItemText(index, loc.profile_display_name(str(name)))

        self._updating_language_combo = True
        self.language_combo.blockSignals(True)
        lang_index = self.language_combo.findData(loc.locale)
        if lang_index >= 0:
            self.language_combo.setCurrentIndex(lang_index)
        self.language_combo.blockSignals(False)
        self._updating_language_combo = False

        self.live_vision_button.setText(loc.t("button.start_live_vision"))
        self.start_button.setText(loc.t("button.start"))
        self.pause_button.setText(loc.t("button.pause"))
        self.resume_button.setText(loc.t("button.resume"))
        self.stop_button.setText(loc.t("button.stop"))
        self.emergency_button.setText(loc.t("button.emergency"))

        self.state_group.setTitle(loc.t("group.engine_state"))
        self.preview_group.setTitle(loc.t("group.computer_vision"))
        self.preview_header_label.setText(loc.t("label.preview"))
        self.objects_group.setTitle(loc.t("group.objects"))
        self.log_group.setTitle(loc.t("group.journal"))
        self.save_frame_button.setText(loc.t("button.save_frame"))
        self.save_frame_button.setToolTip(loc.t("tooltip.save_frame"))
        self.save_diag_frames_check.setText(loc.t("checkbox.save_diag_frames"))
        self.save_diag_frames_check.setToolTip(loc.t("tooltip.save_diag_frames"))
        self.record_diag_button.setToolTip(loc.t("tooltip.record_diag"))
        self._update_diag_record_button()
        self.copy_journal_button.setText(loc.t("button.copy_journal"))
        self.clear_journal_button.setText(loc.t("button.clear_journal"))
        self.export_diagnostics_button.setText(loc.t("button.export_diagnostics"))
        if self._last_diag_result is not None:
            self.controller_diag_label.setText(
                loc.diagnostic_result_text(self._last_diag_result, mode=self._last_diag_mode)
            )
        else:
            self.controller_diag_label.setText(loc.t("diag.idle"))
        self._update_diag_metrics_label()
        if self.preview_label.pixmap() is None or self.preview_label.pixmap().isNull():
            self.preview_label.setText(
                loc.t("preview.live_starting")
                if self._live_session is not None
                else loc.t("preview.placeholder")
            )
        self._update_found_count(self.objects_list.count())
        self._update_templates_info()
        self._on_field_changed()
        self.mode_info_label.setText(loc.t("label.mode_info", value=loc.mode_title(self._current_mode())))
        self._update_real_readiness()
        self._update_diag_metrics_label()

    def _on_language_changed(self, index: int) -> None:
        if self._updating_language_combo or self._closing:
            return
        locale = self.language_combo.itemData(index)
        if not locale or locale == self.loc.locale:
            return
        if not self._config_controls_enabled():
            self._updating_language_combo = True
            previous = self.language_combo.findData(self.loc.locale)
            self.language_combo.blockSignals(True)
            if previous >= 0:
                self.language_combo.setCurrentIndex(previous)
            self.language_combo.blockSignals(False)
            self._updating_language_combo = False
            return
        try:
            self.loc.set_locale(str(locale))
            save_language(str(locale))
        except (ValueError, OSError) as exc:
            self._show_error(self.loc.t("title.error_settings"), str(exc))
            return
        # Clear language-specific dynamic views so no mixed-language lines remain.
        self._objects_list_clear()
        self.preview_label.setPixmap(QPixmap())
        self._last_preview_key = None
        self.journal_view.clear()
        self._journal_records.clear()
        self.route_info_label.setText(self.loc.t("label.route_info", value=self.loc.t("value.none")))
        self.target_info_label.setText(
            self.loc.t(
                "label.proposed_target" if self._current_mode() == "live_vision" else "label.target_info",
                value=self.loc.t("value.none"),
            )
        )
        self._retranslate_ui()
        self._append_journal(self.loc.t("log.language_changed", language=locale_display_name(self.loc.locale)))
        self._update_status()
        self._update_controls()

    # ------------------------------------------------------------------ initial options/mode/windows
    def _set_mode_combo(self, mode: str) -> None:
        index = self.mode_combo.findData(mode)
        self.mode_combo.blockSignals(True)
        self.mode_combo.setCurrentIndex(index if index >= 0 else 0)
        self.mode_combo.blockSignals(False)
        self._mode = str(self.mode_combo.currentData() or "simulate")

    def _apply_initial_options(self) -> None:
        opts = self._initial_options
        self.frames_edit.setText(opts.frames_dir or "")
        self.region_edit.setText(format_region(opts.region) if opts.region else "")
        self.window_combo.setCurrentText(opts.window_title or self.window_combo.currentText() or "Roblox")
        self.real_consent_check.setChecked(bool(opts.allow_real_input))

    def _current_mode(self) -> str:
        data = self.mode_combo.currentData() if hasattr(self, "mode_combo") else self._mode
        return str(data) if data in ("simulate", "replay", "live_vision", "real") else "simulate"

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
            if title in self._windows_by_title:
                title = f"{title} [#{info.hwnd}]"
            if title:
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
            self._update_real_readiness()
            self._update_controls()

    def _refresh_windows_clicked(self) -> None:
        self._refresh_windows(populate_region=True)
        self._append_journal(
            self.loc.t(
                "log.windows_found",
                count=len(self._windows_by_title),
                title=self.window_combo.currentText() or self.loc.t("value.none"),
            )
        )
        self._update_real_readiness()
        self._update_controls()

    def _browse_frames_clicked(self) -> None:
        start_dir = self.frames_edit.text().strip() or str(Path.cwd())
        directory = QFileDialog.getExistingDirectory(self, self.loc.t("dialog.choose_frames"), start_dir)
        if directory:
            self.frames_edit.setText(directory)
            self._update_controls()

    # ------------------------------------------------------------------ profile/widget binding
    def _apply_profile_to_widgets(self, profile: Profile) -> None:
        index = self.field_combo.findData(profile.field_id)
        if index >= 0:
            self.field_combo.setCurrentIndex(index)
        self.cannon_check.setChecked(profile.cannon_enabled)
        anchor = profile.movement.player_anchor
        self.player_anchor_edit.setText(
            f"{anchor[0]:.3f},{anchor[1]:.3f}" if anchor is not None else ""
        )
        self.roi_edit.setText(",".join(f"{float(v):.3f}" for v in profile.detection_roi))
        self.threshold_spin.setValue(profile.confidence_threshold)
        self._select_token_filter_from_profile(profile)
        settings = profile.token_map()
        for token_id in self.catalog.token_order:
            setting = settings.get(token_id) or TokenSetting(token_id, True, 50)
            self._enabled_checks[token_id].setChecked(setting.enabled)
            self._priority_spins[token_id].setValue(setting.priority)
        self._base_profile = profile.copy()
        self._update_templates_info()
        self._on_field_changed()

    def _parse_anchor_text(self, text: str) -> tuple[float, float] | None:
        text = text.strip()
        if not text:
            return None
        parts = [part.strip() for part in text.replace(";", ",").split(",") if part.strip()]
        if len(parts) != 2:
            raise ConfigError(self.loc.t("error.invalid_calibration"))
        try:
            x, y = (float(part) for part in parts)
        except ValueError as exc:
            raise ConfigError(self.loc.t("error.invalid_calibration")) from exc
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ConfigError(self.loc.t("error.invalid_calibration"))
        return (x, y)

    def _parse_roi_text(self, text: str) -> tuple[float, float, float, float]:
        text = text.strip()
        if not text:
            return (0.0, 0.0, 1.0, 1.0)
        parts = [part.strip() for part in text.replace(";", ",").split(",") if part.strip()]
        if len(parts) != 4:
            raise ConfigError(self.loc.t("error.invalid_roi"))
        try:
            x, y, w, h = (float(part) for part in parts)
        except ValueError as exc:
            raise ConfigError(self.loc.t("error.invalid_roi")) from exc
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and 0.01 <= w <= 1.0 and 0.01 <= h <= 1.0):
            raise ConfigError(self.loc.t("error.invalid_roi"))
        if x + w > 1.0001 or y + h > 1.0001:
            raise ConfigError(self.loc.t("error.invalid_roi"))
        return (x, y, w, h)

    def _profile_from_ui(self) -> Profile:
        profile = self._base_profile.copy()
        profile.field_id = str(self.field_combo.currentData())
        profile.cannon_enabled = self.cannon_check.isChecked()
        profile.confidence_threshold = float(self.threshold_spin.value())
        if hasattr(self, "player_anchor_edit"):
            anchor = self._parse_anchor_text(self.player_anchor_edit.text())
            roi = self._parse_roi_text(self.roi_edit.text())
            profile.detection_roi = roi
            base_anchor = self._base_profile.movement.player_anchor
            calibrated = bool(
                self._base_profile.movement.calibrated
                and anchor is not None
                and base_anchor is not None
                and abs(anchor[0] - base_anchor[0]) <= 1e-9
                and abs(anchor[1] - base_anchor[1]) <= 1e-9
            )
            profile.movement = replace(profile.movement, player_anchor=anchor, calibrated=calibrated)
        if hasattr(self, "token_filter_combo"):
            data = self.token_filter_combo.currentData()
            if data and str(data) != "all":
                profile.token_filter_mode = "single"
                profile.token_filter_id = str(data)
            else:
                profile.token_filter_mode = "all"
                profile.token_filter_id = None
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
        selected = selected_name or self.profile_combo.currentData() or self._base_profile.name
        selected = str(selected)
        if selected and selected not in names:
            names.insert(0, selected)
        if not names:
            names = [self._base_profile.name]
        self._updating_profile_combo = True
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for name in names:
            self.profile_combo.addItem(self.loc.profile_display_name(name), name)
        index = self.profile_combo.findData(selected)
        self.profile_combo.setCurrentIndex(index if index >= 0 else 0)
        self.profile_combo.blockSignals(False)
        self._updating_profile_combo = False

    def _on_profile_combo_changed(self, _index: int) -> None:
        if self._updating_profile_combo or self._closing:
            return
        name = self.profile_combo.currentData()
        if not name or not self._config_controls_enabled():
            return
        name = str(name)
        candidate = self.profiles_dir / f"{name}.json"
        if candidate.is_file():
            self._load_profile_from(candidate)

    def _save_profile_clicked(self) -> None:
        name = self.profile_combo.currentData()
        if not name:
            self._save_profile_dialog()
            return
        self._save_profile_to(self.profiles_dir / f"{name}.json")

    def _save_profile_dialog(self) -> None:
        default = self.profiles_dir / f"{self._base_profile.name or 'profile'}.json"
        path, _ = QFileDialog.getSaveFileName(
            self, self.loc.t("dialog.save_profile"), str(default), "JSON (*.json)"
        )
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
            self._show_error(self.loc.t("title.error_save_profile"), self.loc.error_message(exc))
            return False
        self._base_profile = profile.copy()
        selected = profile.name if saved.parent.resolve() == self.profiles_dir.resolve() else str(
            self.profile_combo.currentData() or profile.name
        )
        self._refresh_profile_combo(selected)
        self._append_journal(self.loc.t("log.profile_saved", path=str(saved)))
        return True

    def _load_profile_from(self, path: str | Path) -> bool:
        try:
            loaded = self._store.load_file(Path(path))
        except (ConfigError, OSError, ValueError) as exc:
            self._show_error(self.loc.t("title.error_load_profile"), self.loc.error_message(exc))
            return False
        self._apply_profile_to_widgets(loaded)
        if Path(path).resolve().parent == self.profiles_dir.resolve():
            self._refresh_profile_combo(loaded.name)
        self._append_journal(self.loc.t("log.profile_loaded", path=str(path)))
        self._update_status()
        self._update_controls()
        return True

    def _field_display_name(self) -> str:
        field_id = str(self.field_combo.currentData() or "")
        fallback = self.catalog.fields[field_id].name if field_id in self.catalog.fields else field_id
        return self.loc.field_name(field_id, fallback)

    def _on_field_changed(self, *_args) -> None:
        if not hasattr(self, "field_info_label"):
            return
        self.field_info_label.setText(
            self.loc.t("label.field_info", value=self._field_display_name() or self.loc.t("value.none"))
        )
        if self.engine is None:
            self.route_info_label.setText(self.loc.t("label.route_info", value=self.loc.t("value.none")))
        self._update_real_readiness()

    def _on_token_settings_changed(self, *_args) -> None:
        self._update_templates_info()

    def _update_templates_info(self) -> None:
        enabled = sum(1 for check in self._enabled_checks.values() if check.isChecked())
        self.templates_info_label.setText(
            self.loc.t(
                "templates.info",
                total=len(self.catalog.token_order),
                enabled=enabled,
                fields=len(self.catalog.field_order),
                path=str(self.catalog.asset_dir),
            )
        )
        self.templates_info_label.setToolTip(self.loc.t("tooltip.templates"))

    # ------------------------------------------------------------------ mode helpers
    def _mode_changed(self, *_args) -> None:
        mode = self._current_mode()
        previous_mode = self._mode
        self._mode = mode
        if previous_mode != mode:
            self._clear_preview()
            self._dispose_controller_diag(reset_label=True)
        if (
            previous_mode != mode
            and self.engine is not None
            and self.engine.state in (SessionState.IDLE, SessionState.STOPPED)
            and self._live_session is None
        ):
            self._dispose_bundle()
            self._objects_list_clear()
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText(self.loc.t("preview.placeholder"))
            self._last_preview_key = None
            self._backend_error = None
            self._waiting_focus = False
        self.mode_hint_label.setText(self.loc.mode_hint(mode))
        self.mode_info_label.setText(self.loc.t("label.mode_info", value=self.loc.mode_title(mode)))
        if self.engine is None and self._live_session is None:
            self.route_info_label.setText(self.loc.t("label.route_info", value=self.loc.t("value.none")))
            self.target_info_label.setText(
                self.loc.t(
                    "label.proposed_target" if mode == "live_vision" else "label.target_info",
                    value=self.loc.t("value.none"),
                )
            )
        self._update_status()
        self._update_real_readiness()
        self._update_controls()

    # ------------------------------------------------------------------ real mode readiness
    def _compute_real_readiness(self) -> RealModeReadiness | None:
        if not hasattr(self, "real_readiness_label") or self._current_mode() != "real":
            return None
        try:
            profile = self._profile_from_ui()
        except ConfigError:
            profile = self._base_profile
        report = getattr(self, "_environment_report", None)
        packages = report.packages if report is not None else None
        windows = list(self._windows_by_title.keys())
        window_title = self.window_combo.currentText().strip() or None
        try:
            region = self._parse_region_text(self.region_edit.text())
        except ConfigError as exc:
            readiness = check_real_mode_readiness(
                catalog=self.catalog,
                profile=profile,
                region=None,
                window_title=window_title,
                allow_real_input=self.real_consent_check.isChecked(),
                windows=windows,
                packages=packages,
            )
            checks = tuple(
                PreflightCheck("capture", "blocked", str(exc))
                if check.code == "capture"
                else check
                for check in readiness.checks
            )
            return RealModeReadiness(checks=checks)
        return check_real_mode_readiness(
            catalog=self.catalog,
            profile=profile,
            region=region,
            window_title=window_title,
            allow_real_input=self.real_consent_check.isChecked(),
            windows=windows,
            packages=packages,
        )

    def _real_readiness_text(self, readiness: RealModeReadiness | None) -> str:
        loc = self.loc
        if readiness is None:
            return ""
        lines = [loc.t("preflight.banner.ready" if readiness.ready else "preflight.banner.blocked")]
        for check in readiness.checks:
            mark = "✓" if check.status == "ok" else ("⚠" if check.status == "warning" else "✖")
            lines.append(f"{mark} {loc.preflight_text(check)}")
        return "\n".join(lines)

    def _update_real_readiness(self) -> None:
        if not hasattr(self, "real_readiness_label"):
            return
        visible = self._current_mode() == "real"
        self.real_readiness_label.setVisible(visible)
        self.real_check_button.setVisible(visible)
        if not visible:
            self._real_readiness = None
            return
        readiness = self._compute_real_readiness()
        self._real_readiness = readiness
        text = self._real_readiness_text(readiness)
        self.real_readiness_label.setText(text)
        self.real_readiness_label.setToolTip(text)

    def _check_real_readiness_clicked(self) -> None:
        self._update_real_readiness()
        readiness = self._real_readiness
        if readiness is None:
            return
        level = "info" if readiness.ready else "warning"
        self._append_journal(self._real_readiness_text(readiness), level=level)

    def _on_real_input_changed(self, *_args) -> None:
        self._update_real_readiness()

    def _parse_region_text(self, text: str) -> tuple[int, int, int, int] | None:
        text = text.strip()
        if not text:
            return None
        parts = [part.strip() for part in text.replace("x", ",").replace(";", ",").split(",") if part.strip()]
        if len(parts) != 4:
            raise ConfigError(self.loc.t("error.region_format"))
        try:
            left, top, width, height = (int(part) for part in parts)
        except ValueError as exc:
            raise ConfigError(self.loc.t("error.region_numbers")) from exc
        if width <= 0 or height <= 0:
            raise ConfigError(self.loc.t("error.region_positive"))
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

    def _build_runtime_options(
        self, mode: str, *, start_at_field: bool = False, single_target: bool = False
    ) -> RuntimeOptions:
        region = self._resolve_region() if mode in ("real", "live_vision") else None
        frames_dir = self.frames_edit.text().strip() or None
        window_title = self.window_combo.currentText().strip() or None
        allow_real = self.real_consent_check.isChecked()
        if mode == "replay" and not frames_dir:
            raise ConfigError(self.loc.t("error.replay_frames_missing"))
        if mode == "real":
            if not allow_real:
                raise ConfigError(self.loc.t("error.real_consent_required"))
            if not window_title:
                raise ConfigError(self.loc.t("error.real_window_title_required"))
        target = self._windows_by_title.get(window_title)
        if target and mode in ("real", "live_vision"):
            window_title = target.title
        if mode == "live_vision" and target:
            region = target.region
            self.region_edit.setText(format_region(region))
        return RuntimeOptions(
            target_window=target if mode == "live_vision" or (mode == "real" and target and region == target.region) else None,
            mode=mode,
            frames_dir=frames_dir,
            region=region,
            window_title=window_title,
            allow_real_input=allow_real,
            tick_interval_s=0.02,
            loop_frames=True,
            journal_path=str(paths.default_logs_dir() / "journal.jsonl"),
            focus_grace_s=5.0,
            start_at_field=bool(start_at_field),
            single_target=bool(single_target),
        )

    # ------------------------------------------------------------------ live vision
    def _live_error_text(self) -> str:
        if not self._live_error:
            return ""
        code, detail = self._live_error
        return self.loc.live_error_text(code, detail)

    def _clear_preview(self) -> None:
        self._hide_overlay_window()
        self._overlay_error = ""
        self._preview_frame = self._live_snapshot = None
        self._preview_proposed = None
        self._preview_observations = []
        self._preview_lost = []
        self._display_observations = []
        self._objects_list_clear()
        self.source_label.clear()
        self.preview_label.clear()

    def _start_live_from_toolbar(self) -> None:
        if not self._config_controls_enabled():
            return
        self.mode_combo.setCurrentIndex(self.mode_combo.findData("live_vision"))
        self._refresh_windows(populate_region=True)
        if self.window_combo.currentText().strip() not in self._windows_by_title:
            self.tabs.setCurrentWidget(self.farm_tab)
            self.window_combo.setFocus()
            self._show_error(self.loc.t("title.live_start_error"), self.loc.t("frame.select_window"))
            return
        self.tabs.setCurrentWidget(self.vision_tab)
        self._start_live_vision()

    def _start_live_vision(self) -> None:
        self._clear_preview()
        try:
            profile = self._profile_from_ui()
            options = self._build_runtime_options("live_vision")
        except ConfigError as exc:
            self._show_error(self.loc.t("title.error_live_settings"), self.loc.error_message(exc))
            return
        if self._live_vision_factory is None:
            self._show_error(
                self.loc.t("title.live_unavailable"), self.loc.t("error.live_factory_missing")
            )
            return
        self._dispose_controller_diag(reset_label=True)
        self._dispose_bundle()
        self._dispose_live()
        self._live_error = None
        self._live_snapshot = None
        self._objects_list_clear()
        self.preview_label.setPixmap(QPixmap())
        self.preview_label.setText(self.loc.t("preview.live_starting"))
        try:
            token = self._live_token = object()
            session = self._live_vision_factory(
                profile,
                options,
                lambda snapshot: self._bridge.live_snapshot.emit(token, snapshot),
                lambda code, detail="": self._bridge.live_error.emit(token, code, detail),
            )
        except Exception as exc:
            self._live_token = None
            self.preview_label.clear()
            self.source_label.setText(str(exc))
            self._show_error(self.loc.t("title.live_start_error"), self.loc.runtime_error_message(exc))
            return
        self._live_session = session
        if self._diag_recorder is not None:
            try:
                session.add_recorder(self._diag_recorder)
            except Exception:
                logger.exception("cannot attach diagnostic recorder to Live Vision")
        self._base_profile = profile.copy()
        region_text = format_region(options.region) if options.region is not None else self.loc.t("log.live_region_full")
        self._append_journal(
            self.loc.t(
                "log.live_started",
                region=region_text,
                threshold=profile.confidence_threshold,
            )
        )
        self._update_status()
        self._update_controls()
        try:
            session.start()
        except Exception as exc:
            self._on_live_error("generic", str(exc))

    def _stop_live(self, reason: str = "user_stop") -> None:
        session = self._live_session
        self._live_session = None
        self._live_token = None
        self._hide_overlay_window()
        if session is not None:
            try:
                session.stop()
            except Exception:
                logger.exception("error stopping Live Vision")
            try:
                session.close()
            except Exception:
                logger.exception("error closing Live Vision")
            self._append_journal(
                self.loc.t("log.live_stopped", reason=self.loc.reason_text(reason))
            )
        self._live_error = None
        self._update_status()
        self._update_controls()

    def _dispose_live(self) -> None:
        session = self._live_session
        self._live_session = None
        self._live_token = None
        self._hide_overlay_window()
        if session is not None:
            if self._diag_recorder is not None:
                try:
                    session.remove_recorder(self._diag_recorder)
                except Exception:
                    pass
            try:
                session.stop()
            except Exception:
                pass
            try:
                session.close()
            except Exception:
                pass

    def _receive_snapshot(self, token, snapshot):
        if token is self._live_token:
            self._on_live_snapshot(snapshot)

    def _receive_error(self, token, code, detail):
        if token is self._live_token:
            self._on_live_error(code, detail)

    def _on_live_snapshot(self, snapshot: LiveVisionSnapshot) -> None:
        if self._closing:
            return
        if not snapshot.capture_ok:
            self._on_live_error(snapshot.error_code or "generic", snapshot.error or "")
            return
        if self._live_session is None or self._current_mode() != "live_vision":
            return
        if getattr(getattr(self._live_session, "capture", None), "waiting_for_focus", False):
            return
        self._live_snapshot = snapshot
        self._live_error = None
        proposed = snapshot.proposed.observation if snapshot.proposed is not None else None
        lost = list(getattr(snapshot, "lost_observations", ()) or ())
        self._update_preview(snapshot.frame, snapshot.observations, proposed, lost)
        self._set_objects(snapshot.observations, proposed, lost)
        self._process_detection_events(list(snapshot.observations), lost)
        if snapshot.proposed is not None:
            target = snapshot.proposed
            summary = self.loc.t(
                "target.summary",
                name=self.loc.token_name(target.token_type),
                priority=target.priority,
                confidence=target.confidence,
            )
            self.target_info_label.setText(self.loc.t("label.proposed_target", value=summary))
            target_text = self.loc.t(
                "target.summary_live",
                name=self.loc.token_name(target.token_type),
                priority=target.priority,
            )
        else:
            self.target_info_label.setText(self.loc.t("label.proposed_target", value=self.loc.t("value.none")))
            target_text = self.loc.t("value.none")
        self._append_journal(
            self.loc.t(
                "log.live_snapshot",
                frame=snapshot.frame_index,
                found=len(snapshot.observations),
                target=target_text,
            )
        )
        self._update_diag_metrics_label()
        self._update_status()
        self._update_controls()

    def _on_live_error(self, code: str, detail: str = "") -> None:
        if self._closing:
            return
        if not detail and code not in ("capture_unavailable", "capture_error", "vision_error", "generic"):
            detail = code
            code = "generic"
        self._clear_preview()
        self.source_label.setText(self.loc.live_error_text(code, detail))
        self._live_token = None
        self._live_error = (code, detail)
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
        self._append_journal(
            self.loc.t("log.live_error", message=self.loc.live_error_text(code, detail))
        )
        self._update_diag_metrics_label()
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
    def _start_clicked(self, *_args: Any, start_at_field: bool = False, single_target: bool = False) -> None:
        mode = self._current_mode()
        if mode == "live_vision":
            self._start_live_vision()
            return
        if mode == "real":
            self._update_real_readiness()
            readiness = self._real_readiness
            if readiness is not None and not readiness.ready:
                reasons = "; ".join(
                    self.loc.preflight_text(check) for check in readiness.blocking
                )
                self._show_error(
                    self.loc.t("title.start_error"),
                    self.loc.t("error.preflight_blocked", reasons=reasons),
                )
                return
        try:
            profile = self._profile_from_ui()
            options = self._build_runtime_options(
                mode, start_at_field=start_at_field, single_target=single_target
            )
        except ConfigError as exc:
            self._show_error(self.loc.t("title.error_settings"), self.loc.error_message(exc))
            return
        except Exception as exc:
            self._show_error(self.loc.t("title.error_settings"), self.loc.runtime_error_message(exc))
            return
        if single_target:
            self._append_journal(self.loc.t("log.starting_single_collect"))
        self._last_controller_command = None
        self._last_movement_reason = "no_command"
        self._last_player_pos = None
        self._last_target_display = None
        self._update_movement_status_label()
        self._dispose_controller_diag(reset_label=True)
        self._dispose_live()
        self._dispose_bundle()
        self._clear_preview()
        self._start_pending = True
        self._backend_error = None
        self._waiting_focus = False
        self.route_info_label.setText(self.loc.t("label.route_info", value=self.loc.t("value.none")))
        self.target_info_label.setText(self.loc.t("label.target_info", value=self.loc.t("value.none")))
        self._set_objects([], None)
        self._last_preview_key = None
        self._append_journal(
            self.loc.t(
                "log.starting_session",
                mode=self.loc.mode_title(mode),
                profile=profile.name,
                field=self.loc.field_name(profile.field_id, self.catalog.fields[profile.field_id].name),
                cannon=self.loc.t("log.cannon_on" if profile.cannon_enabled else "log.cannon_off"),
                threshold=profile.confidence_threshold,
            )
        )
        try:
            bundle = self._runtime_factory(options, profile)
        except Exception as exc:
            self._start_pending = False
            self._show_error(self.loc.t("title.start_error"), self.loc.runtime_error_message(exc))
            self._update_status()
            self._update_controls()
            return
        self._attach_engine(bundle)
        self._base_profile = profile.copy()
        try:
            from config.diagnostics import save_last_mode

            save_last_mode(mode)
        except Exception:
            pass
        self._update_status()
        self._update_controls()
        try:
            self.runner.start(profile, start_at_field=start_at_field)
        except Exception as exc:
            self._start_pending = False
            self._show_error(
                self.loc.t("title.engine_start_error"), self.loc.runtime_error_message(exc)
            )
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
        elif self._controller_diagnostics is not None and self._controller_diagnostics.is_active:
            self._release_controller_diag_clicked()

    def _emergency_clicked(self) -> None:
        self._append_journal(self.loc.t("log.emergency_pressed"), level="warning")
        self._dispose_controller_diag(reset_label=True)
        if self._live_session is not None:
            self._stop_live("emergency_stop")
        elif self.runner is not None:
            self.runner.emergency_stop("gui_emergency_stop")
        else:
            self._update_controls()

    def _show_error(self, title: str, message: str) -> None:
        self._append_journal(self.loc.t("log.error_prefix", title=title, message=message), level="error")
        QMessageBox.warning(self, title, message)

    # ------------------------------------------------------------------ engine events
    def _on_engine_event(self, event: EngineEvent) -> None:
        if self._closing or self.engine is None:
            return
        self._start_pending = False
        if self._diag_recorder is not None:
            try:
                self._diag_recorder.record_event(event)
            except Exception:
                pass
        self._append_journal(self.loc.format_event(event), level=None)
        self._handle_movement_event(event)
        if event.kind == EventKind.WAITING_FOR_FOCUS:
            self._waiting_focus = True
        elif event.kind in (EventKind.FOCUS_ACQUIRED, EventKind.FAULT):
            self._waiting_focus = False
        if event.kind == EventKind.ROUTE_SELECTED:
            data = event.data
            method = self.loc.route_method(str(data.get("route_method", "")))
            self.route_info_label.setText(
                self.loc.t(
                    "label.route_info",
                    value=f"{data.get('route_id', self.loc.t('value.none'))} ({method})",
                )
            )
            field_id = str(data.get("field_id", ""))
            fallback = str(data.get("field_name") or field_id)
            self.field_info_label.setText(
                self.loc.t("label.field_info", value=self.loc.field_name(field_id, fallback))
            )
        elif event.kind == EventKind.TARGET_SELECTED:
            target = event.data.get("target", {})
            summary = self.loc.t(
                "target.summary",
                name=self.loc.token_name(str(target.get("token_type", "?"))),
                priority=int(target.get("priority", 0) or 0),
                confidence=float(target.get("confidence", 0.0) or 0.0),
            )
            self.target_info_label.setText(self.loc.t("label.target_info", value=summary))
        elif event.kind == EventKind.TARGET_SWITCHED:
            target = event.data.get("to", {})
            summary = self.loc.t(
                "target.summary",
                name=self.loc.token_name(str(target.get("token_type", "?"))),
                priority=int(target.get("priority", 0) or 0),
                confidence=float(target.get("confidence", 0.0) or 0.0),
            )
            self.target_info_label.setText(self.loc.t("label.target_info", value=summary))
        elif event.kind in (EventKind.TARGET_LOST, EventKind.COLLECT_CONFIRMED, EventKind.COLLECT_UNCONFIRMED):
            self.target_info_label.setText(self.loc.t("label.target_info", value=self.loc.t("value.none")))
        elif event.kind == EventKind.TARGETS_OBSERVED:
            self._refresh_engine_preview()
            if self.engine is not None:
                self._process_detection_events(list(self.engine.last_observations))
        if event.kind == EventKind.FAULT:
            self._backend_error = str(event.data.get("fault") or "fault")
            self._waiting_focus = False
        elif event.kind == EventKind.STATE_CHANGED and event.data.get("to") == "NAVIGATING":
            self._backend_error = None
        self._update_diag_metrics_label()
        self._update_status()
        self._update_controls()
        if self.engine is not None and self.engine.state == SessionState.STOPPED and not self._start_pending:
            self._hide_overlay_window()
            self._waiting_focus = False

    # ------------------------------------------------------------------ preview and object list
    def _update_found_count(self, count: int) -> None:
        self.objects_count_label.setText(self.loc.t("label.found_count", count=int(count)))

    def _objects_list_clear(self) -> None:
        self.objects_list.clear()
        self._update_found_count(0)

    def _set_objects(self, observations: list[Any], proposed: Any = None, lost: list[Any] | None = None) -> None:
        self.objects_list.blockSignals(True)
        self.objects_list.clear()
        self._selected_object_index = None
        active = list(observations or [])
        lost_list = list(lost or [])
        self._display_observations = active + lost_list
        proposed_obs = getattr(proposed, "observation", proposed)
        proposed_key = None
        if proposed_obs is not None:
            proposed_key = (proposed_obs.token_type, proposed_obs.bbox)
        for obs in self._display_observations:
            marker = ""
            if proposed_key is not None and (obs.token_type, obs.bbox) == proposed_key:
                marker = self.loc.t("object.target_marker")
            bx, by, bw, bh = obs.bbox
            status = str(getattr(obs, "status", "candidate") or "candidate")
            status_text = self.loc.t(f"status.class.{status}")
            track_id = getattr(obs, "track_id", None)
            row = self.loc.t(
                "object.row",
                marker=marker,
                name=self.loc.token_name(obs.token_type),
                confidence=obs.confidence,
                x=obs.center[0],
                y=obs.center[1],
                priority="",
            ) + self.loc.t(
                "object.details",
                bbox=f"{bx},{by},{bw},{bh}",
                scale=float(getattr(obs, "scale", 1.0) or 1.0),
            ) + self.loc.t(
                "object.meta",
                track=track_id if track_id is not None else self.loc.t("value.none"),
                status=status_text,
            )
            self.objects_list.addItem(row)
        self.objects_list.blockSignals(False)
        self._update_found_count(len(active))
        if lost_list:
            self.objects_count_label.setText(self.loc.t("label.found_count_lost", count=len(active), lost=len(lost_list)))
        self._update_object_detail()

    def _refresh_engine_preview(self) -> None:
        if self.engine is None:
            return
        frame, observations, lost = self.engine.preview_snapshot
        if frame is None:
            return
        self._update_preview(frame, observations, None, lost)
        self._set_objects(observations, None, lost)
        self._process_detection_events(list(observations), lost)
        self._last_preview_key = self._frame_key(frame, observations)

    def _frame_key(self, frame: Any, observations: list[Any]) -> tuple:
        return (
            getattr(frame, "sequence", None),
            round(float(getattr(frame, "timestamp", 0.0) or 0.0), 4),
            tuple((obs.token_type, obs.bbox, round(obs.confidence, 3)) for obs in observations),
        )

    def _update_capture_wait(self):
        session = self._live_session
        if session is None:
            return
        capture = getattr(session, "capture", None)
        if getattr(capture, "waiting_for_focus", False):
            if self._preview_frame is not None:
                self._clear_preview()
            self.source_label.setText(self.loc.t("frame.focus", window=capture.window.title))
            self.capture_state_label.setText(self.loc.t("overlay.waiting_frame"))

    def _tick_preview(self) -> None:
        if self._closing or self.engine is None or self._live_session is not None:
            return
        frame, observations, lost = self.engine.preview_snapshot
        if frame is None:
            return
        key = self._frame_key(frame, observations)
        if key == self._last_preview_key:
            return
        self._last_preview_key = key
        self._update_preview(frame, observations, None, lost)
        self._set_objects(observations, None, lost)
        self._process_detection_events(list(observations), lost)
        self._update_diag_metrics_label()

    def _update_preview(self, frame: Any, observations: list[Any], proposed: Any = None, lost: list[Any] | None = None) -> None:
        if frame is None:
            return
        captured = time.time() - (time.monotonic() - frame.timestamp) if frame.timestamp is not None else time.time()
        captured = frame.metadata.get("captured_at", captured)
        self.source_label.setText(self.loc.t(
            "frame.source", mode=self.loc.mode_title(self._current_mode()), source=frame.source,
            window=frame.metadata.get("window", "—"), width=frame.width, height=frame.height,
            stamp=time.strftime("%H:%M:%S", time.localtime(captured))))
        self._preview_frame = frame
        self._preview_observations = list(observations or [])
        self._preview_proposed = proposed
        self._preview_lost = list(lost or [])
        if not self.objects_list.count() and self._display_observations:
            pass
        try:
            display_names = {}
            for obs in list(self._preview_observations) + self._preview_lost:
                token_type = str(getattr(obs, "token_type", ""))
                display_names[token_type] = self.loc.token_name(token_type)
            annotated = annotate_frame(
                frame.image,
                self._preview_observations + self._preview_lost,
                proposed,
                display_names=display_names,
                status_labels=self._status_labels(),
                highlight_bbox=self._selected_bbox(),
            )
            rgb = np.ascontiguousarray(cv2.cvtColor(annotated, cv2.COLOR_BGR2RGB))
            height, width = rgb.shape[:2]
            image = QImage(rgb.data, width, height, int(rgb.strides[0]), QImage.Format.Format_RGB888).copy()
            pixmap = QPixmap.fromImage(image)
            self.preview_label.set_frame_size(int(frame.width), int(frame.height))
            target_w = max(160, self.preview_label.width() - 4)
            target_h = max(120, self.preview_label.height() - 4)
            self.preview_label.setPixmap(
                pixmap.scaled(
                    QSize(target_w, target_h),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            self._update_overlay_window()
        except Exception as exc:
            self._hide_overlay_window()
            self._overlay_error = str(exc)
            logger.exception("failed to update vision preview")

    # ------------------------------------------------------------------ status and controls
    def _update_status(self) -> None:
        loc = self.loc
        mode = self._current_mode()
        self.mode_info_label.setText(loc.t("label.mode_info", value=loc.mode_title(mode)))
        self._update_templates_info()
        none = loc.t("value.none")
        if mode == "live_vision" or self._live_session is not None:
            running = self._live_session is not None
            snapshot = self._live_snapshot
            error_text = self._live_error_text()
            proposed_summary = none
            if snapshot is not None and snapshot.proposed is not None:
                proposed_summary = loc.t(
                    "target.summary_live",
                    name=loc.token_name(snapshot.proposed.token_type),
                    priority=snapshot.proposed.priority,
                )
            self.target_info_label.setText(loc.t("label.proposed_target", value=proposed_summary))
            if running and self._live_error is None:
                self.status_label.setText(loc.t("status.live.running"))
                self.capture_state_label.setText(loc.t("status.capture.active" if snapshot else "overlay.waiting_frame"))
                self.backend_state_label.setText(loc.t("status.engine.live_running"))
                self.stats_label.setText(
                    loc.t(
                        "stats.live_summary",
                        frames=snapshot.frame_index if snapshot else 0,
                        found=len(snapshot.observations) if snapshot else 0,
                        target=proposed_summary,
                        errors=0,
                    )
                )
            elif self._live_error:
                self.status_label.setText(loc.t("status.live.error"))
                self.capture_state_label.setText(loc.t("status.capture.error"))
                self.backend_state_label.setText(loc.t("status.engine.error", message=error_text))
                self.stats_label.setText(loc.t("stats.live_error", error=error_text))
            else:
                self.status_label.setText(loc.t("status.live.stopped"))
                self.capture_state_label.setText(loc.t("status.capture.inactive"))
                self.backend_state_label.setText(loc.t("status.engine.ready"))
                self.stats_label.setText(loc.t("stats.live_idle"))
            return

        self.target_info_label.setText(loc.t("label.target_info", value=none))
        if self.engine is None:
            self.status_label.setText(loc.t("status.idle", mode=loc.mode_title(mode)))
            self.capture_state_label.setText(loc.t("status.capture.inactive"))
            self.backend_state_label.setText(loc.t("status.engine.ready"))
            self.route_info_label.setText(loc.t("label.route_info", value=none))
            self.stats_label.setText(
                loc.t("stats.engine_summary", c=0, u=0, a=0, e=0, p=0)
            )
            return

        state = self.engine.state
        stats = self.engine.stats.snapshot()
        self.status_label.setText(loc.t("status.engine_state", label=loc.state_name(state.value)))
        if self._start_pending:
            self.capture_state_label.setText(loc.t("status.capture.starting"))
            self.backend_state_label.setText(loc.t("status.engine.starting"))
        elif self._waiting_focus:
            self.capture_state_label.setText(loc.t("status.capture.waiting_focus"))
        elif state in ACTIVE_STATES:
            self.capture_state_label.setText(loc.t("status.capture.active"))
        elif state == SessionState.PAUSED:
            self.capture_state_label.setText(loc.t("status.capture.paused"))
        elif state == SessionState.RECOVERING:
            self.capture_state_label.setText(loc.t("status.capture.recovering"))
        elif self._backend_error:
            self.capture_state_label.setText(loc.t("status.capture.stopped"))
        else:
            self.capture_state_label.setText(loc.t("status.capture.stopped"))
        if self._backend_error:
            self.backend_state_label.setText(
                loc.t("status.engine.error", message=loc.fault_text(self._backend_error))
            )
        elif state in ACTIVE_STATES or state in (SessionState.PAUSED, SessionState.RECOVERING):
            self.backend_state_label.setText(loc.t("status.engine.running"))
        elif self._start_pending:
            self.backend_state_label.setText(loc.t("status.engine.starting"))
        else:
            self.backend_state_label.setText(
                loc.t("status.engine.stopped" if state == SessionState.STOPPED else "status.engine.ready")
            )
        self.stats_label.setText(
            loc.t(
                "stats.engine_summary",
                c=stats["confirmed_collections"],
                u=stats["unconfirmed_collections"],
                a=stats["collect_attempts"],
                e=stats["errors"],
                p=stats["pauses"],
            )
        )

    def _config_controls_enabled(self) -> bool:
        if self._closing or self._start_pending:
            return False
        if self._live_session is not None:
            return False
        if self.engine is not None:
            return self.engine.state in (SessionState.IDLE, SessionState.STOPPED)
        return True

    def _update_controls(self) -> None:
        mode = self._current_mode()
        config_enabled = self._config_controls_enabled()
        self.live_vision_button.setEnabled(config_enabled)
        for widget in (
            self.profile_combo,
            self.mode_combo,
            self.language_combo,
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
        self.region_edit.setReadOnly(mode == "live_vision")
        replay_enabled = config_enabled and mode == "replay"
        self.frames_edit.setEnabled(replay_enabled)
        self.browse_frames_button.setEnabled(replay_enabled)
        self.real_consent_check.setVisible(mode == "real")
        self.real_consent_check.setEnabled(config_enabled and mode == "real")
        self.real_readiness_label.setVisible(mode == "real")
        self.real_check_button.setVisible(mode == "real")
        self.real_check_button.setEnabled(config_enabled and mode == "real")
        for button in (*self._diag_action_buttons.values(), self.diag_release_button):
            button.setEnabled(config_enabled)
        for widget in (
            self.token_filter_combo,
            self.overlay_check,
            self.notifications_check,
            self.notify_filter_combo,
            self.annotation_save_button,
            self.annotation_correct_button,
            self.annotation_false_button,
            self.annotation_relabel_button,
            self.annotation_add_button,
            self.annotation_save_json_button,
            self.manual_token_combo,
        ):
            widget.setEnabled(config_enabled or widget in (self.overlay_check,))
        self._update_overlay_status()
        for widget in (
            self.player_anchor_edit,
            self.roi_edit,
            self.apply_calibration_button,
            self.movement_test_button,
            self.single_collect_button,
            self.gather_field_button,
            self.camera_calibration_button,
            self.route_calibration_button,
        ):
            widget.setEnabled(config_enabled)
        self.save_frame_button.setEnabled(not self._closing)
        self.record_diag_button.setEnabled(not self._closing)
        self.save_diag_frames_check.setEnabled(not self._closing and self._diag_recorder is None)
        self.copy_journal_button.setEnabled(not self._closing)
        self.clear_journal_button.setEnabled(not self._closing)
        self.export_diagnostics_button.setEnabled(not self._closing)
        self._update_real_readiness()
        self._update_diag_record_button()

        if self._live_session is not None:
            self.start_button.setEnabled(False)
            self.pause_button.setEnabled(False)
            self.resume_button.setEnabled(False)
            self.stop_button.setEnabled(True)
            self.emergency_button.setEnabled(True)
            return
        if self.engine is None:
            diag_active = bool(
                self._controller_diagnostics is not None and self._controller_diagnostics.is_active
            )
            self.start_button.setEnabled(config_enabled)
            self.pause_button.setEnabled(False)
            self.resume_button.setEnabled(False)
            self.stop_button.setEnabled(diag_active)
            self.emergency_button.setEnabled(diag_active)
            return
        state = self.engine.state
        idle_or_stopped = state in (SessionState.IDLE, SessionState.STOPPED) and not self._start_pending
        self.start_button.setEnabled(idle_or_stopped and config_enabled)
        self.pause_button.setEnabled(state in ACTIVE_STATES)
        self.resume_button.setEnabled(state == SessionState.PAUSED)
        self.stop_button.setEnabled(state in ACTIVE_STATES or state in (SessionState.PAUSED, SessionState.RECOVERING))
        self.emergency_button.setEnabled(state in ACTIVE_STATES or state in (SessionState.PAUSED, SessionState.RECOVERING))

    # ------------------------------------------------------------------ calibration and tests
    def _update_calibration_label(self) -> None:
        if not hasattr(self, "calibration_status_label"):
            return
        profile = self._base_profile
        text = self.loc.calibration_status_text(profile.movement, profile.detection_roi)
        self.calibration_status_label.setText(text)
        self.calibration_status_label.setToolTip(text)

    def _movement_status_text(self) -> str:
        loc = self.loc
        movement = self._base_profile.movement
        if self._last_player_pos is not None:
            player_text = f"({self._last_player_pos[0]:.0f},{self._last_player_pos[1]:.0f})"
        elif movement.player_anchor is not None:
            player_text = f"({movement.player_anchor[0]:.2f},{movement.player_anchor[1]:.2f})"
        else:
            player_text = loc.t("calibration.anchor_unset")
        target_text = self._last_target_display or loc.t("value.none")
        command_text = self._last_controller_command or loc.t("movement_status.no_command")
        reason_text = loc.movement_reason(self._last_movement_reason)
        return loc.t(
            "movement_status.line",
            player=player_text,
            target=target_text,
            command=command_text,
            reason=reason_text,
        )

    def _update_movement_status_label(self) -> None:
        if not hasattr(self, "movement_status_label"):
            return
        text = self._movement_status_text()
        self.movement_status_label.setText(text)
        self.movement_status_label.setToolTip(text)

    def _handle_movement_event(self, event: EngineEvent) -> None:
        kind = event.kind
        data = event.data or {}
        if kind == EventKind.CONTROLLER_COMMAND:
            action = str(data.get("action", "?"))
            key = str(data.get("key") or data.get("button") or "")
            phase = str(data.get("phase", ""))
            duration = data.get("duration_ms")
            command = f"{action} {key} [{phase}]"
            if duration is not None:
                command += f" {float(duration):.1f}ms"
            if action == "release_all":
                command = f"release_all [{phase}]"
            self._last_controller_command = command
        elif kind == EventKind.MOVEMENT_COMMAND:
            movement = data.get("movement") or {}
            target = data.get("target") or {}
            keys_text = ",".join(str(k) for k in (data.get("keys") or movement.get("keys") or []))
            self._last_controller_command = f"movement {keys_text} [sent]"
            self._last_movement_reason = "movement_pulse_started"
            if target:
                self._last_target_display = self.loc.token_name(str(target.get("token_type", "?")))
            if movement.get("player_x") is not None:
                self._last_player_pos = (float(movement["player_x"]), float(movement["player_y"]))
        elif kind in (EventKind.MOVEMENT_PROGRESS, EventKind.MOVEMENT_NO_PROGRESS):
            movement = data.get("movement") or {}
            self._last_movement_reason = "no_progress" if kind == EventKind.MOVEMENT_NO_PROGRESS else "within_arrive_radius"
            if movement.get("player_x") is not None:
                self._last_player_pos = (float(movement["player_x"]), float(movement["player_y"]))
        elif kind == EventKind.TARGET_REACHED:
            movement = data.get("movement") or {}
            target = data.get("target") or {}
            if target:
                self._last_target_display = self.loc.token_name(str(target.get("token_type", "?")))
            if movement.get("player_x") is not None:
                self._last_player_pos = (float(movement["player_x"]), float(movement["player_y"]))
            self._last_movement_reason = "within_arrive_radius"
        elif kind == EventKind.TARGET_SELECTED:
            target = data.get("target") or {}
            if target:
                self._last_target_display = self.loc.token_name(str(target.get("token_type", "?")))
        elif kind == EventKind.TARGET_LOST:
            self._last_movement_reason = "target_lost"
        elif kind == EventKind.FAULT:
            fault = str(data.get("fault") or "")
            if fault in ("movement_uncalibrated", "movement_stuck", "route_unverified", "stuck"):
                self._last_movement_reason = fault
        elif kind == EventKind.COLLECT_UNCONFIRMED:
            verification = data.get("verification") or {}
            reason = str(verification.get("reason") or "")
            if reason in ("target_still_visible", "disappeared_without_observable_change"):
                self._last_movement_reason = reason
        self._update_movement_status_label()

    def _apply_calibration_clicked(self) -> None:
        try:
            anchor = self._parse_anchor_text(self.player_anchor_edit.text())
            roi = self._parse_roi_text(self.roi_edit.text())
            if anchor is None:
                raise ConfigError(self.loc.t("error.invalid_calibration"))
            profile = self._profile_from_ui()
            profile.detection_roi = roi
            profile.movement = replace(profile.movement, player_anchor=anchor, calibrated=True)
            profile = validate_profile(normalize_profile(profile, self.catalog), self.catalog)
        except (ConfigError, ValueError) as exc:
            self._show_error(self.loc.t("title.error_settings"), self.loc.error_message(exc))
            return
        self._base_profile = profile.copy()
        self._update_calibration_label()
        self._append_journal(
            self.loc.t(
                "log.calibration_applied",
                x=anchor[0],
                y=anchor[1],
                roi=",".join(f"{v:.2f}" for v in roi),
            )
        )
        self._update_controls()

    def _movement_test_clicked(self) -> None:
        profile = self._base_profile
        if not profile.movement.calibrated or profile.movement.player_anchor is None:
            self._last_movement_reason = "movement_uncalibrated"
            self._update_movement_status_label()
            self._append_journal(self.loc.t("log.movement_test_uncalibrated"), level="warning")
            return
        self._run_controller_diag("forward")
        self._last_movement_reason = "test_command_sent_unverified"
        self._append_journal(
            self.loc.t("log.movement_test_started", keys="W")
        )
        self._update_movement_status_label()

    def _single_collect_test_clicked(self) -> None:
        if self._current_mode() == "live_vision":
            self._append_journal(self.loc.t("log.single_collect_unavailable"), level="warning")
            return
        self._start_clicked(start_at_field=True, single_target=True)

    def _gather_field_clicked(self) -> None:
        if self._current_mode() == "live_vision":
            self._append_journal(self.loc.t("log.single_collect_unavailable"), level="warning")
            return
        self._start_clicked(start_at_field=True, single_target=False)

    def _camera_calibration_clicked(self) -> None:
        self._run_controller_diag("camera_left")
        self._append_journal(self.loc.t("log.camera_calibration"))

    def _route_calibration_clicked(self) -> None:
        try:
            report = build_calibration_report(self.catalog)
            directory = default_diagnostics_dir()
            field_id = str(self.field_combo.currentData() or "field")
            target = directory / f"route_calibration_{field_id}.json"
            target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            self._show_error(self.loc.t("title.error_export"), self.loc.runtime_error_message(exc))
            return
        summary = report["summary"]
        self._append_journal(
            self.loc.t(
                "log.route_calibration",
                summary=(
                    f"fields={summary['fields']} routes={summary['routes']} "
                    f"calibrated={summary['calibrated_routes']} uncalibrated={summary['uncalibrated_routes']}; {target}"
                ),
            )
        )

    # ------------------------------------------------------------------ CV-02 filters / notifications / overlay / annotation
    def _refresh_token_filter_combos(self) -> None:
        if not hasattr(self, "token_filter_combo"):
            return
        loc = self.loc
        self._updating_filter_combo = True
        try:
            for combo, first_label in (
                (self.token_filter_combo, loc.t("filter.all_tokens")),
                (self.notify_filter_combo, loc.t("filter.all_detected")),
            ):
                previous = combo.currentData() if combo.count() else None
                combo.blockSignals(True)
                combo.clear()
                combo.addItem(first_label, "all")
                for token_id in self.catalog.token_order:
                    combo.addItem(loc.token_name(token_id), token_id)
                if previous is not None:
                    index = combo.findData(previous)
                    combo.setCurrentIndex(index if index >= 0 else 0)
                combo.blockSignals(False)
            manual = self.manual_token_combo
            previous_manual = manual.currentData() if manual.count() else None
            manual.blockSignals(True)
            manual.clear()
            for token_id in self.catalog.token_order:
                manual.addItem(loc.token_name(token_id), token_id)
            if previous_manual is not None:
                index = manual.findData(previous_manual)
                if index >= 0:
                    manual.setCurrentIndex(index)
            manual.blockSignals(False)
        finally:
            self._updating_filter_combo = False

    def _select_token_filter_from_profile(self, profile: Profile) -> None:
        if not hasattr(self, "token_filter_combo") or self.token_filter_combo.count() == 0:
            self._refresh_token_filter_combos()
        self._updating_filter_combo = True
        try:
            target = profile.token_filter_id if profile.token_filter_mode == "single" else "all"
            index = self.token_filter_combo.findData(target)
            self.token_filter_combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            self._updating_filter_combo = False

    def _on_token_filter_changed(self, _index: int = 0) -> None:
        if self._updating_filter_combo or self._closing:
            return
        self._update_annotation_status()

    def _update_notifier_settings(self, *_args: Any) -> None:
        if not hasattr(self, "notifications_check"):
            return
        allowed_data = self.notify_filter_combo.currentData() if self.notify_filter_combo.count() else "all"
        allowed = None if not allowed_data or str(allowed_data) == "all" else {str(allowed_data)}
        self._notifier.set_enabled(self.notifications_check.isChecked())
        self._notifier.set_allowed(allowed)

    def _show_notification(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.notifications_label.setText(text)
        self.notifications_label.setVisible(True)
        if hasattr(self, "detection_history_list"):
            self.detection_history_list.addItem(f"[{stamp}] {text}")
            self.detection_history_list.scrollToBottom()
        QTimer.singleShot(5000, lambda current=text: self._clear_notification(current))

    def _clear_notification(self, text: str) -> None:
        if self.notifications_label.text() == text and not self._closing:
            self.notifications_label.setVisible(False)

    def _process_detection_events(self, observations: list[Any], lost: list[Any] | None = None) -> None:
        if not hasattr(self, "notifications_check"):
            return
        self._update_notifier_settings()
        loc = self.loc
        for obs in list(observations or []):
            text = self._notifier.maybe_notify(
                obs,
                loc.token_name(str(getattr(obs, "token_type", ""))),
                notify_template=lambda name, pct: loc.t("notify.token_found", name=name, confidence=pct),
            )
            if text:
                self._show_notification(text)

    def _update_diag_metrics_raw(self, metrics: Any = None) -> None:
        if not hasattr(self, "cv_diagnostics_label"):
            return
        metrics = metrics if metrics is not None else self._current_vision_metrics()
        data = {}
        if metrics is not None:
            if hasattr(metrics, "to_dict"):
                data = metrics.to_dict()
            elif isinstance(metrics, dict):
                data = metrics
        profile = self._base_profile
        roi_text = ",".join(f"{v:.2f}" for v in profile.detection_roi)
        if data:
            text = self.loc.t(
                "cv.diagnostics",
                templates=int(data.get("template_count", 0) or 0),
                roi=roi_text,
                capture_fps=float(data.get("capture_fps", 0.0) or 0.0),
                process_fps=float(data.get("process_fps", 0.0) or 0.0),
                process_ms=float(data.get("process_ms", 0.0) or 0.0),
                p95_ms=float(data.get("p95_ms", data.get("process_ms", 0.0)) or 0.0),
                full_scan_ms=float(data.get("full_scan_ms", 0.0) or 0.0),
                tracking_ms=float(data.get("tracking_ms", 0.0) or 0.0),
                missed=int(data.get("missed_frames", 0) or 0),
            )
        else:
            text = self.loc.t("cv.diagnostics_idle", templates=len(self.catalog.token_order), roi=roi_text)
        self.cv_diagnostics_label.setText(text)
        self.cv_diagnostics_label.setToolTip(text)

    def _update_overlay_status(self) -> None:
        if not hasattr(self, "overlay_status_label"):
            return
        support = overlay_support()
        overlay = self._overlay_window
        if not support["supported"]:
            text = self.loc.t("overlay.unsupported", platform=support["platform"])
        elif not self.overlay_check.isChecked():
            text = self.loc.t("overlay.disabled")
        elif self._overlay_error:
            text = self.loc.t("overlay.error", reason=self._overlay_error)
        elif self._current_mode() not in ("live_vision", "real"):
            text = self.loc.t("overlay.offline")
        elif overlay and overlay.isVisible() and overlay.capture_excluded:
            text = self.loc.t("overlay.active", count=len(overlay.items))
        else:
            text = self.loc.t("overlay.waiting")
        self.overlay_status_label.setText(text)
        self.overlay_check.setEnabled(support["supported"])

    def _overlay_items(self) -> list[OverlayItem]:
        items: list[OverlayItem] = []
        loc = self.loc
        for obs in self._preview_observations + self._preview_lost:
            status = str(getattr(obs, "status", "candidate") or "candidate")
            items.append(
                OverlayItem(
                    bbox=tuple(float(v) for v in obs.bbox),
                    label=loc.token_name(str(obs.token_type)),
                    confidence=float(obs.confidence),
                    track_id=getattr(obs, "track_id", None),
                    status=status,
                )
            )
        return items

    def _update_overlay_window(self) -> None:
        if not self.overlay_check.isChecked() or not overlay_support()["supported"]:
            return
        from capture.windows import current_window, foreground_matches

        frame = self._preview_frame
        self._overlay_error = ""
        mode = self._current_mode()
        live = mode == "live_vision" and self._live_session is not None
        real = (mode == "real" and self.engine is not None
                and self.engine.state not in (SessionState.IDLE, SessionState.STOPPED, SessionState.PAUSED))
        if frame is None or not (live or real):
            self._hide_overlay_window()
            return
        try:
            hwnd = frame.metadata.get("hwnd")
            if frame.source != "mss" or not hwnd:
                raise RuntimeError(self.loc.t("overlay.no_window"))
            region = (*frame.origin, frame.width, frame.height)

            def valid():
                return (time.monotonic() - frame.timestamp < 2.0
                        and foreground_matches(hwnd)
                        and current_window(hwnd, frame.metadata["window"]).region == region)

            if not valid():
                self._hide_overlay_window()
                return
            if self._overlay_window is None:
                self._overlay_window = OverlayWindow(self)
            overlay = self._overlay_window
            overlay.set_target(hwnd=hwnd, window_valid=valid)
            overlay.set_geometry_from_frame(frame.origin, (frame.width, frame.height))
            overlay.set_items(self._overlay_items())
            if not overlay.isVisible() and not overlay.show_overlay() and valid():
                raise RuntimeError(self.loc.t("overlay.capture_exclusion_failed"))
        except Exception as exc:
            self._hide_overlay_window()
            self._overlay_error = str(exc)
        self._update_overlay_status()

    def _hide_overlay_window(self) -> None:
        if self._overlay_window is not None:
            try:
                self._overlay_window.hide_overlay()
            except Exception:
                pass

    def _on_overlay_toggled(self, checked: bool) -> None:
        if self._closing:
            return
        support = overlay_support()
        if checked and not support.get("supported", False):
            self.overlay_check.blockSignals(True)
            self.overlay_check.setChecked(False)
            self.overlay_check.blockSignals(False)
            self._append_journal(self.loc.t("overlay.unsupported", platform=support.get("platform", "?")), level="warning")
            self._update_overlay_status()
            return
        self._overlay_error = ""
        if checked:
            self._update_overlay_window()
        else:
            self._hide_overlay_window()
        self._update_overlay_status()

    def _annotation_session_obj(self) -> AnnotationSession:
        if self._annotation_session is None:
            self._annotation_session = AnnotationSession(default_diagnostics_dir() / "dataset")
        return self._annotation_session

    def _status_labels(self) -> dict[str, str]:
        loc = self.loc
        return {
            status: loc.t(f"status.class.{status}")
            for status in ("candidate", "confirmed", "ambiguous", "lost", "unknown", "target")
        }

    def _ensure_annotation_frame(self) -> Any:
        if self._annotation_frame is not None:
            return self._annotation_frame
        if self._preview_frame is None:
            self._append_journal(self.loc.t("annotation.no_frame"), level="warning")
            return None
        frame = self._preview_frame
        session = self._annotation_session_obj()
        obs = [o for o in self._preview_observations if getattr(o, "status", "") != "lost"]
        names = {str(getattr(o, "token_type", "")): self.loc.token_name(str(getattr(o, "token_type", ""))) for o in self._display_observations}
        try:
            self._annotation_frame = session.add_frame(
                frame.image,
                obs,
                display_names=names,
                status_labels=self._status_labels(),
                highlight_bbox=self._selected_bbox(),
            )
            session.save()
        except Exception as exc:
            self._show_error(self.loc.t("title.error_export"), self.loc.runtime_error_message(exc))
            return None
        self._update_annotation_status()
        return self._annotation_frame

    def _update_annotation_status(self) -> None:
        if not hasattr(self, "annotation_status_label"):
            return
        loc = self.loc
        session = self._annotation_session
        if session is None:
            strategy = loc.t("filter.all_tokens")
            combo_data = self.token_filter_combo.currentData() if hasattr(self, "token_filter_combo") and self.token_filter_combo.count() else "all"
            if combo_data and str(combo_data) != "all":
                strategy = loc.token_name(str(combo_data))
            text = loc.t("annotation.idle", filter=strategy)
        else:
            current = self._annotation_frame
            path = session.annotation_path
            if current is not None:
                text = loc.t(
                    "annotation.status_current",
                    file=current.file,
                    predictions=len(current.predictions),
                    objects=len(current.objects),
                    path=str(path),
                )
            else:
                text = loc.t("annotation.status_saved", frames=len(session.frames), path=str(path))
        self.annotation_status_label.setText(text)
        self.annotation_status_label.setToolTip(text)

    def _annotation_selected_prediction_index(self) -> int | None:
        frame = self._annotation_frame
        if frame is None or self._selected_object_index is None:
            return None
        if not 0 <= self._selected_object_index < len(frame.predictions):
            return None
        return self._selected_object_index

    def _annotation_save_frame_clicked(self) -> None:
        self._annotation_frame = None
        if self._ensure_annotation_frame() is not None:
            self._append_journal(self.loc.t("annotation.frame_saved", path=str(self._annotation_session.annotation_path)))

    def _annotation_correct_clicked(self) -> None:
        frame = self._ensure_annotation_frame()
        index = self._annotation_selected_prediction_index()
        if frame is None or index is None:
            self._append_journal(self.loc.t("annotation.select_prediction"), level="warning")
            return
        try:
            self._annotation_session_obj().accept_detection(index, frame=frame)
            self._annotation_session_obj().save()
        except Exception as exc:
            self._show_error(self.loc.t("title.error_settings"), self.loc.runtime_error_message(exc))
            return
        self._update_annotation_status()
        self._append_journal(self.loc.t("annotation.accepted", index=index))

    def _annotation_false_clicked(self) -> None:
        frame = self._ensure_annotation_frame()
        index = self._annotation_selected_prediction_index()
        if frame is None or index is None:
            self._append_journal(self.loc.t("annotation.select_prediction"), level="warning")
            return
        try:
            self._annotation_session_obj().reject_detection(index, frame=frame)
            self._annotation_session_obj().save()
        except Exception as exc:
            self._show_error(self.loc.t("title.error_settings"), self.loc.runtime_error_message(exc))
            return
        self._update_annotation_status()
        self._append_journal(self.loc.t("annotation.rejected", index=index))

    def _annotation_relabel_clicked(self) -> None:
        frame = self._ensure_annotation_frame()
        index = self._annotation_selected_prediction_index()
        if frame is None or index is None:
            self._append_journal(self.loc.t("annotation.select_prediction"), level="warning")
            return
        names = [self.loc.token_name(tid) for tid in self.catalog.token_order]
        current_token = self.manual_token_combo.currentData()
        current_index = self.manual_token_combo.findData(current_token)
        label, ok = QInputDialog.getItem(
            self, self.loc.t("dialog.relabel_token"), self.loc.t("label.manual_token"), names, max(0, current_index), False
        )
        if not ok or not label:
            return
        try:
            token_id = self.catalog.token_order[names.index(label)]
        except ValueError:
            return
        self._annotation_relabel_selected(token_id)

    def _annotation_relabel_selected(self, token_id: str) -> None:
        frame = self._ensure_annotation_frame()
        index = self._annotation_selected_prediction_index()
        if frame is None or index is None:
            self._append_journal(self.loc.t("annotation.select_prediction"), level="warning")
            return
        try:
            self._annotation_session_obj().relabel_detection(index, token_id, frame=frame)
            self._annotation_session_obj().save()
        except Exception as exc:
            self._show_error(self.loc.t("title.error_settings"), self.loc.runtime_error_message(exc))
            return
        self._update_annotation_status()
        self._append_journal(self.loc.t("annotation.relabelled", index=index, token=self.loc.token_name(token_id)))

    def _annotation_add_clicked(self) -> None:
        if self._preview_frame is None:
            self._append_journal(self.loc.t("annotation.no_frame"), level="warning")
            return
        token_id = self.manual_token_combo.currentData() if hasattr(self, "manual_token_combo") else None
        if not token_id:
            return
        self._pending_manual_token = str(token_id)
        self.preview_label.region_select_enabled = True
        self._append_journal(self.loc.t("annotation.drag_region", token=self.loc.token_name(self._pending_manual_token)))

    def _on_manual_region_selected(self, x: int, y: int, w: int, h: int) -> None:
        token_id = self._pending_manual_token or (
            self.manual_token_combo.currentData() if hasattr(self, "manual_token_combo") else None
        )
        if not token_id:
            return
        frame = self._ensure_annotation_frame()
        if frame is None:
            return
        try:
            self._annotation_session_obj().add_manual_object(str(token_id), (x, y, w, h), frame=frame)
            self._annotation_session_obj().save()
        except Exception as exc:
            self._show_error(self.loc.t("title.error_settings"), self.loc.runtime_error_message(exc))
            return
        self._pending_manual_token = None
        self.preview_label.region_select_enabled = False
        self._update_annotation_status()
        self._append_journal(
            self.loc.t(
                "annotation.manual_added",
                token=self.loc.token_name(str(token_id)),
                bbox=f"{x},{y},{w},{h}",
            )
        )

    def _annotation_save_json_clicked(self) -> None:
        session = self._annotation_session_obj()
        try:
            path = session.save()
        except Exception as exc:
            self._show_error(self.loc.t("title.error_export"), self.loc.runtime_error_message(exc))
            return
        self._update_annotation_status()
        self._append_journal(self.loc.t("annotation.json_saved", path=str(path), frames=len(session.frames)))

    # ------------------------------------------------------------------ preview / object interaction
    def _selected_bbox(self) -> tuple[int, int, int, int] | None:
        index = self._selected_object_index
        if index is None or not (0 <= index < len(self._display_observations)):
            return None
        obs = self._display_observations[index]
        return tuple(int(v) for v in obs.bbox)  # type: ignore[return-value]

    def _update_object_detail(self) -> None:
        if not hasattr(self, "object_detail_label"):
            return
        loc = self.loc
        index = self._selected_object_index
        if index is None or not (0 <= index < len(self._display_observations)):
            text = loc.t("object.detail_idle")
        else:
            obs = self._display_observations[index]
            status = str(getattr(obs, "status", "candidate") or "candidate")
            name = loc.token_name(str(obs.token_type))
            runner = getattr(obs, "runner_up", None)
            runner_text = loc.token_name(str(runner)) if runner else loc.t("value.none")
            margin = getattr(obs, "margin", None)
            text = loc.t(
                "object.detail",
                name=name,
                token_id=str(obs.token_type),
                status=loc.t(f"status.class.{status}"),
                confidence=float(obs.confidence) * 100.0,
                track=getattr(obs, "track_id", None) if getattr(obs, "track_id", None) is not None else loc.t("value.none"),
                scale=float(getattr(obs, "scale", 1.0) or 1.0),
                bbox=",".join(str(int(v)) for v in obs.bbox),
                cx=obs.center[0],
                cy=obs.center[1],
                runner=runner_text,
                margin=(f"{float(margin):.3f}" if margin is not None else loc.t("value.none")),
            )
        self.object_detail_label.setText(text)
        self.object_detail_label.setToolTip(text)

    def _on_object_selected(self, row: int) -> None:
        self._selected_object_index = row if row is not None and row >= 0 else None
        self._update_object_detail()
        if self._preview_frame is not None:
            self._update_preview(self._preview_frame, self._preview_observations, self._preview_proposed, self._preview_lost)

    def _on_preview_frame_clicked(self, frame_x: float, frame_y: float) -> None:
        best_index = None
        best_area = None
        for index, obs in enumerate(self._display_observations):
            x, y, w, h = obs.bbox
            if x <= frame_x <= x + w and y <= frame_y <= y + h:
                area = w * h
                if best_area is None or area < best_area:
                    best_area = area
                    best_index = index
        if best_index is not None:
            self.objects_list.setCurrentRow(best_index)
        else:
            self.objects_list.setCurrentRow(-1)

    # ------------------------------------------------------------------ controller diagnostics
    def _prepare_controller_diagnostics(self) -> tuple[Any, str] | None:
        mode = self._current_mode()
        if mode == "real":
            if not self.real_consent_check.isChecked():
                self._show_error(
                    self.loc.t("title.error_settings"),
                    self.loc.t("error.real_consent_required"),
                )
                return None
            title = self.window_combo.currentText().strip()
            if not title:
                self._show_error(
                    self.loc.t("title.error_settings"),
                    self.loc.t("error.real_window_title_required"),
                )
                return None
            try:
                monitor = create_focus_monitor(title)
                focused = bool(monitor.has_focus())
            except Exception as exc:
                self._show_error(
                    self.loc.t("title.error_settings"),
                    self.loc.t("error.focus_monitor_unavailable") + f" ({exc})",
                )
                return None
            if not focused:
                self._show_error(
                    self.loc.t("title.error_settings"),
                    self.loc.t("error.diag_real_focus_required"),
                )
                return None
            if self._diag_controller is None or not self._diag_is_real:
                self._dispose_controller_diag(reset_label=False)
                try:
                    from controller.pynput_controller import PynputController

                    self._diag_controller = PynputController()
                except Exception as exc:
                    self._show_error(
                        self.loc.t("title.error_settings"),
                        self.loc.t(
                            "error.diag_controller_init",
                            detail=self.loc.runtime_error_message(exc),
                        ),
                    )
                    return None
                self._diag_is_real = True
            result_mode = "real"
        else:
            if self._diag_controller is None or self._diag_is_real:
                self._dispose_controller_diag(reset_label=False)
                self._diag_controller = SimulatedController(initial_cursor=(320.0, 180.0))
                self._diag_is_real = False
            result_mode = "simulate"
        if (
            self._controller_diagnostics is None
            or self._controller_diagnostics.controller is not self._diag_controller
        ):
            self._controller_diagnostics = ControllerDiagnostics(
                self._diag_controller,
                clock=time.monotonic,
                hold_ms=300,
            )
        return self._controller_diagnostics, result_mode

    def _run_controller_diag(self, action: str) -> None:
        if self._closing:
            return
        prepared = self._prepare_controller_diagnostics()
        if prepared is None:
            return
        diagnostics, mode = prepared
        try:
            if action == "sequence":
                result = diagnostics.perform("sequence", sequence=("forward", "back", "left", "right"))
            else:
                result = diagnostics.perform(action)
        except Exception as exc:
            self._show_error(
                self.loc.t("title.error_settings"),
                self.loc.runtime_error_message(exc),
            )
            return
        if result is not None:
            self._on_diag_result(result, mode)
        if diagnostics.is_active and not self._diag_timer.isActive():
            self._diag_timer.start()
        self._update_controls()

    def _on_diag_result(self, result: DiagnosticResult, mode: str) -> None:
        self._last_diag_result = result
        self._last_diag_mode = mode
        text = self.loc.diagnostic_result_text(result, mode=mode)
        self.controller_diag_label.setText(text)
        self.controller_diag_label.setToolTip(self.loc.t("diag.hint"))
        level = "error" if result.phase == "error" else "info"
        self._append_journal(text, level=level)
        keys_text = ",".join(result.keys) if result.keys else self.loc.t("movement_status.no_command")
        self._last_controller_command = f"{result.action} {keys_text} [{result.phase}]"
        if result.action in ("forward", "back", "left", "right", "sequence"):
            self._last_movement_reason = "test_command_sent_unverified"
        self._update_movement_status_label()

    def _tick_controller_diag(self) -> None:
        diagnostics = self._controller_diagnostics
        if diagnostics is None:
            timer = getattr(self, "_diag_timer", None)
            if timer is not None:
                timer.stop()
            return
        try:
            results = diagnostics.tick(time.monotonic())
        except Exception as exc:
            self._show_error(
                self.loc.t("title.error_settings"),
                self.loc.runtime_error_message(exc),
            )
            results = []
        for result in results:
            self._on_diag_result(result, self._last_diag_mode)
        if not diagnostics.is_active and self._diag_timer.isActive():
            self._diag_timer.stop()

    def _release_controller_diag_clicked(self) -> None:
        diagnostics = self._controller_diagnostics
        if diagnostics is None:
            self.controller_diag_label.setText(self.loc.t("diag.idle"))
            return
        try:
            result = diagnostics.stop()
        except Exception as exc:
            self._show_error(
                self.loc.t("title.error_settings"),
                self.loc.runtime_error_message(exc),
            )
            return
        finally:
            if self._diag_timer.isActive():
                self._diag_timer.stop()
        self._on_diag_result(result, self._last_diag_mode)

    def _dispose_controller_diag(self, *, reset_label: bool = True) -> None:
        timer = getattr(self, "_diag_timer", None)
        if timer is not None:
            timer.stop()
        diagnostics = getattr(self, "_controller_diagnostics", None)
        if diagnostics is not None:
            try:
                diagnostics.close()
            except Exception:
                pass
            self._controller_diagnostics = None
        controller = getattr(self, "_diag_controller", None)
        self._diag_controller = None
        self._diag_is_real = False
        if controller is not None:
            try:
                controller.release_all()
            except Exception:
                pass
            closer = getattr(controller, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
        if reset_label:
            self._last_diag_result = None
            if hasattr(self, "controller_diag_label"):
                self.controller_diag_label.setText(self.loc.t("diag.idle"))

    # ------------------------------------------------------------------ vision diagnostics
    def _current_vision_metrics(self) -> Any:
        session = self._live_session
        if session is not None:
            metrics = getattr(session, "last_metrics", None)
            if metrics is not None:
                return metrics
            snapshot = self._live_snapshot
            if snapshot is not None:
                return snapshot
        engine = self.engine
        if engine is not None:
            tracker = getattr(engine, "vision_metrics", None)
            if tracker is not None:
                try:
                    return tracker.snapshot()
                except Exception:
                    return None
        return None

    def _update_diag_metrics_label(self) -> None:
        if not hasattr(self, "diag_metrics_label"):
            return
        text = self.loc.vision_metrics_text(self._current_vision_metrics())
        self.diag_metrics_label.setText(text)
        self.diag_metrics_label.setToolTip(text)
        self._update_diag_metrics_raw(self._current_vision_metrics())

    def _current_frame_context(self) -> tuple[Any, list[Any], Any] | None:
        if self._live_session is not None:
            snapshot = self._live_snapshot or getattr(self._live_session, "last_snapshot", None)
            if snapshot is not None and snapshot.frame is not None:
                return snapshot.frame, list(snapshot.observations), snapshot.proposed
            return None
        engine = self.engine
        if engine is not None:
            frame = getattr(engine, "last_frame", None)
            if frame is not None:
                return frame, list(getattr(engine, "last_observations", []) or []), None
        return None

    def _save_frame_clicked(self) -> bool:
        context = self._current_frame_context()
        if context is None:
            self._append_journal(self.loc.t("log.frame_save_no_data"), level="warning")
            return False
        frame, observations, proposed = context
        stamp = time.strftime("%Y%m%d_%H%M%S")
        directory = default_diagnostics_dir()
        if self._live_session is not None and self._live_snapshot is not None:
            name = f"live_frame_{stamp}_{self._live_snapshot.frame_index}"
        elif self._live_session is not None:
            name = f"live_frame_{stamp}"
        else:
            name = f"session_frame_{stamp}"
        try:
            source_path, annotated_path = save_frame_snapshot(
                directory / name, frame, observations, proposed
            )
        except Exception as exc:
            self._show_error(self.loc.t("title.error_export"), self.loc.runtime_error_message(exc))
            return False
        if source_path is None and annotated_path is None:
            self._append_journal(self.loc.t("log.frame_save_no_data"), level="warning")
            return False
        self._append_journal(
            self.loc.t(
                "log.frame_saved",
                source=str(source_path) if source_path is not None else self.loc.t("value.none"),
                annotated=str(annotated_path) if annotated_path is not None else self.loc.t("value.none"),
            )
        )
        return True

    def _update_diag_record_button(self) -> None:
        if not hasattr(self, "record_diag_button"):
            return
        recording = self._diag_recorder is not None
        self.record_diag_button.setText(
            self.loc.t("button.stop_record_diag" if recording else "button.record_diag")
        )

    def _toggle_diag_recording(self) -> None:
        if self._diag_recorder is not None:
            self._stop_diag_recording()
            return
        directory = default_diagnostics_dir() / f"session_{time.strftime('%Y%m%d_%H%M%S')}"
        save_frames = self.save_diag_frames_check.isChecked()
        try:
            recorder = DiagnosticRecorder(
                directory,
                save_source_frames=save_frames,
                save_annotated_frames=save_frames,
            ).open(
                metadata={
                    "source": "gui",
                    "mode": self._current_mode(),
                    "profile": self._base_profile.name,
                    "threshold": self._base_profile.confidence_threshold,
                    "scales": list(self._base_profile.detection_scales),
                    "collection_mechanic": self._base_profile.collection_mechanic,
                    "template_count": len(self.catalog.token_order),
                    "save_frames": save_frames,
                },
                locale=self.loc.locale,
            )
        except Exception as exc:
            self._show_error(self.loc.t("title.error_export"), self.loc.runtime_error_message(exc))
            return
        self._diag_recorder = recorder
        session = self._live_session
        if session is not None:
            try:
                session.add_recorder(recorder)
            except Exception:
                pass
        self._update_diag_record_button()
        self._append_journal(self.loc.t("log.diag_record_started", path=str(recorder.directory)))

    def _stop_diag_recording(self) -> None:
        recorder = self._diag_recorder
        self._diag_recorder = None
        if recorder is None:
            self._update_diag_record_button()
            return
        session = self._live_session
        if session is not None:
            try:
                session.remove_recorder(recorder)
            except Exception:
                pass
        stats = None
        if self.engine is not None:
            try:
                stats = self.engine.stats.snapshot()
            except Exception:
                stats = None
        try:
            recorder.close(
                stats=stats,
                extra={
                    "mode": self._current_mode(),
                    "live_running": self._live_session is not None,
                    "live_error": self._live_error,
                },
                journal_entries=self._structured_journal_entries(),
            )
        except Exception:
            logger.exception("failed to close diagnostic recorder")
        self._update_diag_record_button()
        self._append_journal(self.loc.t("log.diag_record_stopped", path=str(recorder.directory)))

    def _structured_journal_entries(self) -> list[dict[str, Any]]:
        bundle = self.bundle
        if bundle is not None:
            journal = getattr(bundle, "journal", None)
            entries = getattr(journal, "entries", None)
            if entries:
                return list(entries)
        return list(self._journal_records)

    def _copy_journal_clicked(self) -> bool:
        text = self.journal_view.toPlainText()
        try:
            clipboard = QApplication.clipboard()
            if clipboard is None:
                raise RuntimeError("clipboard unavailable")
            clipboard.setText(text)
        except Exception as exc:
            self._append_journal(self.loc.t("log.journal_copy_failed", error=str(exc)), level="error")
            return False
        self._append_journal(self.loc.t("log.journal_copied"))
        return True

    def _clear_journal_clicked(self) -> None:
        self.journal_view.clear()
        self._journal_records.clear()
        self._append_journal(self.loc.t("log.journal_clear"))

    def _export_diagnostics_to(self, path: str | Path) -> Path | None:
        try:
            metrics = self._current_vision_metrics()
            vision_payload: dict[str, Any] = {}
            if metrics is not None:
                if hasattr(metrics, "to_dict"):
                    vision_payload["metrics"] = metrics.to_dict()
                elif hasattr(metrics, "capture_fps"):
                    vision_payload["metrics"] = {
                        "frames": int(getattr(metrics, "frame_index", 0) or 0),
                        "capture_fps": float(getattr(metrics, "capture_fps", 0.0) or 0.0),
                        "process_fps": float(getattr(metrics, "process_fps", 0.0) or 0.0),
                        "process_ms": float(getattr(metrics, "process_ms", 0.0) or 0.0),
                        "resolution": list(metrics.resolution) if getattr(metrics, "resolution", None) else None,
                        "template_count": int(getattr(metrics, "template_count", 0) or 0),
                        "threshold": float(getattr(metrics, "threshold", 0.0) or 0.0),
                        "missed_frames": int(getattr(metrics, "missed_frames", 0) or 0),
                    }
            session = self._live_session
            if session is not None:
                vision_payload["live_session"] = {
                    "frame_index": int(getattr(session, "last_snapshot").frame_index)
                    if getattr(session, "last_snapshot", None) is not None
                    else 0,
                    "observations": len(getattr(session, "last_snapshot").observations)
                    if getattr(session, "last_snapshot", None) is not None
                    else 0,
                }
            stats = None
            if self.engine is not None:
                stats = self.engine.stats.snapshot()
            target = export_diagnostics_bundle(
                default_export_path() if path is None else path,
                locale=self.loc.locale,
                environment=getattr(self, "_environment_report", None),
                stats=stats,
                vision=vision_payload or None,
                journal_entries=self._structured_journal_entries(),
                profile=self._base_profile,
                extra={
                    "mode": self._current_mode(),
                    "live_running": self._live_session is not None,
                    "live_error": self._live_error,
                    "recording": self._diag_recorder is not None,
                },
            )
        except Exception as exc:
            self._show_error(self.loc.t("title.error_export"), self.loc.runtime_error_message(exc))
            return None
        self._append_journal(self.loc.t("log.diagnostics_exported", path=str(target)))
        return target

    def _export_diagnostics_clicked(self) -> None:
        default = default_export_path()
        path, _ = QFileDialog.getSaveFileName(
            self,
            self.loc.t("dialog.export_diagnostics"),
            str(default),
            "JSON (*.json)",
        )
        if path:
            self._export_diagnostics_to(path)

    # ------------------------------------------------------------------ journal and shutdown
    def _append_journal(self, text: str, *, level: str | None = "info") -> None:
        if level is not None:
            prefix = self.loc.journal_prefix(level)
            line = prefix + str(text)
        else:
            line = str(text)
        records = getattr(self, "_journal_records", None)
        if records is not None:
            records.append(
                {
                    "wall_time": time.time(),
                    "level": level or "info",
                    "text": str(text),
                    "line": line,
                }
            )
            if len(records) > 2000:
                del records[: len(records) - 2000]
        view = getattr(self, "journal_view", None)
        if view is not None:
            view.appendPlainText(line)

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
        try:
            self._dispose_controller_diag(reset_label=False)
        except Exception:
            logger.exception("error disposing controller diagnostics")
        try:
            self._stop_diag_recording()
        except Exception:
            logger.exception("error stopping diagnostic recording")
        self._hide_overlay_window()
        if self._overlay_window is not None:
            try:
                self._overlay_window.close()
            except Exception:
                pass
            self._overlay_window = None
        self._dispose_live()
        self._dispose_bundle()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)


__all__ = ["MainWindow"]
