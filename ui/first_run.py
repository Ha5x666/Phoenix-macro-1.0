"""First-run welcome dialog: resources, dependencies, safe default mode."""

from __future__ import annotations

import html
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from config.diagnostics import (
    OPTIONAL_PACKAGES,
    PACKAGE_LABELS,
    REQUIRED_PACKAGES,
    EnvironmentReport,
)


def format_first_run_html(report: EnvironmentReport) -> str:
    def mark(ok: bool) -> str:
        return "✅" if ok else "❌"

    resources_ok = report.assets_ok and report.fields_ok and report.template_count > 0
    rows = [
        f"<p><b>Ресурсы:</b> {mark(resources_ok)} найдено шаблонов: <b>{report.template_count}</b>, "
        f"полей: <b>{report.field_count}</b>.",
        f"<span style='color:#555'>{html.escape(report.assets_dir)}</span><br>"
        f"<span style='color:#555'>{html.escape(report.fields_file)}</span></p>",
        "<p><b>Зависимости:</b></p><ul>",
    ]
    for name in (*REQUIRED_PACKAGES, *OPTIONAL_PACKAGES):
        version = report.packages.get(name)
        kind = "обязательный" if name in REQUIRED_PACKAGES else "опциональный"
        label = PACKAGE_LABELS.get(name, name)
        value = html.escape(str(version)) if version else "не установлен"
        rows.append(f"<li>{mark(bool(version))} {html.escape(label)} — {value} <i>({kind})</i></li>")
    rows.append("</ul>")
    rows.append(
        "<p><b>Выбранный режим по умолчанию: Simulation</b> — синтетический мир, без Roblox и без реального ввода. "
        "Это самый безопасный способ проверить движок и компьютерное зрение.</p>"
    )
    rows.append(
        "<p><b>Live Vision:</b> выберите режим Live Vision в главном окне, при необходимости нажмите "
        "«Найти окна» и выберите окно игры (или укажите область вручную). Этот режим только смотрит на экран "
        "и показывает найденные токены и предлагаемую цель AI Gather — команды управления не отправляются.</p>"
    )
    rows.append("<p><b>Ограничения и недоступные функции:</b></p><ul>")
    for item in report.limitations:
        rows.append(f"<li>{html.escape(item)}</li>")
    rows.append("</ul>")
    if report.missing_required:
        rows.append(
            "<p style='color:#b00020'><b>Внимание:</b> отсутствуют обязательные зависимости. "
            "Установите их через start.bat (Windows) или start.sh (macOS/Linux).</p>"
        )
    rows.append(
        f"<p><span style='color:#555'>Профили: {html.escape(report.profiles_dir)}<br>"
        f"Журналы: {html.escape(report.logs_dir)}</span></p>"
    )
    return "".join(rows)


class FirstRunDialog(QDialog):
    def __init__(self, report: EnvironmentReport, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.report = report
        self.setWindowTitle("Phoenix Macro — первый запуск")
        self.setMinimumWidth(700)
        self.setMinimumHeight(520)
        layout = QVBoxLayout(self)
        heading = QLabel("<h2>Добро пожаловать в Phoenix Macro</h2>", self)
        layout.addWidget(heading)
        self.report_label = QLabel(format_first_run_html(report), self)
        self.report_label.setTextFormat(Qt.TextFormat.RichText)
        self.report_label.setWordWrap(True)
        self.report_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.report_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.report_label, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.continue_button = QPushButton("Продолжить в Simulation", self)
        self.continue_button.setDefault(True)
        self.exit_button = QPushButton("Выход", self)
        self.continue_button.clicked.connect(self.accept)
        self.exit_button.clicked.connect(self.reject)
        buttons.addWidget(self.continue_button)
        buttons.addWidget(self.exit_button)
        layout.addLayout(buttons)


def report_to_dict(report: EnvironmentReport) -> dict[str, Any]:
    return report.to_dict()


__all__ = ["FirstRunDialog", "format_first_run_html", "report_to_dict"]
