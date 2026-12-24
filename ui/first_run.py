"""First-run welcome dialog: resources, dependencies, safe default mode."""

from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from config.diagnostics import (
    OPTIONAL_PACKAGES,
    REQUIRED_PACKAGES,
    EnvironmentReport,
)
from i18n import DEFAULT_LOCALE, Translator


def format_first_run_html(report: EnvironmentReport, translator: Translator | None = None) -> str:
    loc = translator or Translator(DEFAULT_LOCALE)

    def mark(ok: bool) -> str:
        return "✅" if ok else "❌"

    resources_ok = report.assets_ok and report.fields_ok and report.template_count > 0
    rows = [
        loc.t(
            "first_run.resources",
            mark=mark(resources_ok),
            templates=report.template_count,
            fields=report.field_count,
            assets_path=html.escape(report.assets_dir),
            fields_path=html.escape(report.fields_file),
        ),
        loc.t("first_run.dependencies_header"),
    ]
    for name in (*REQUIRED_PACKAGES, *OPTIONAL_PACKAGES):
        version = report.packages.get(name)
        kind = loc.t("first_run.kind_required" if name in REQUIRED_PACKAGES else "first_run.kind_optional")
        label = html.escape(loc.package_label(name))
        if not version:
            value = loc.t("first_run.not_installed")
        elif str(version) == "installed":
            value = loc.t("first_run.installed")
        else:
            value = html.escape(str(version))
        rows.append(
            loc.t(
                "first_run.package_row",
                mark=mark(bool(version)),
                label=label,
                version=value,
                kind=kind,
            )
        )
    rows.append("</ul>")
    rows.append(loc.t("first_run.default_mode"))
    rows.append(loc.t("first_run.live_vision_hint"))
    rows.append(loc.t("first_run.limitations_header"))
    for item in report.localized_limitations(loc):
        rows.append(f"<li>{html.escape(item)}</li>")
    rows.append("</ul>")
    if report.missing_required:
        rows.append(loc.t("first_run.missing_required_warning"))
    rows.append(
        loc.t(
            "first_run.paths_footer",
            profiles=html.escape(report.profiles_dir),
            logs=html.escape(report.logs_dir),
        )
    )
    return "".join(rows)


class FirstRunDialog(QDialog):
    def __init__(
        self,
        report: EnvironmentReport,
        translator: Translator | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.report = report
        self.loc = translator or Translator(DEFAULT_LOCALE)
        self.setWindowTitle(self.loc.t("first_run.title"))
        self.setMinimumWidth(700)
        self.setMinimumHeight(520)
        layout = QVBoxLayout(self)
        self.heading_label = QLabel(self.loc.t("first_run.heading"), self)
        self.heading_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.heading_label)
        self.report_label = QLabel(format_first_run_html(report, self.loc))
        self.report_label.setTextFormat(Qt.TextFormat.RichText)
        self.report_label.setWordWrap(True)
        self.report_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.report_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.report_label)
        layout.addWidget(scroll, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.continue_button = QPushButton(self.loc.t("button.continue_simulation"), self)
        self.continue_button.setDefault(True)
        self.exit_button = QPushButton(self.loc.t("button.exit"), self)
        self.continue_button.clicked.connect(self.accept)
        self.exit_button.clicked.connect(self.reject)
        buttons.addWidget(self.continue_button)
        buttons.addWidget(self.exit_button)
        layout.addLayout(buttons)


__all__ = ["FirstRunDialog", "format_first_run_html"]
