from __future__ import annotations

import logging
from pathlib import Path

from config import Catalog
from config.diagnostics import get_language, is_first_run
from engine.runtime import RuntimeOptions
from ui.app import run_gui


def test_run_gui_bootstrap_offscreen_smoke(qapp, catalog: Catalog, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "user_data"))
    monkeypatch.setenv("PHOENIX_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PHOENIX_PROFILES_DIR", str(tmp_path / "profiles"))
    options = RuntimeOptions(mode="simulate", journal_path=None)
    exit_code = run_gui(
        catalog=catalog,
        options=options,
        profiles_dir=tmp_path / "profiles",
        initial_profile=catalog.default_profile(),
        log_dir=tmp_path / "logs",
        skip_first_run=True,
        smoke_test_ms=180,
        single_instance=False,
    )
    assert exit_code == 0
    assert (tmp_path / "logs" / "phoenix.log").is_file()
    assert (tmp_path / "profiles").is_dir()
    assert is_first_run() is True  # skipped guide must not be marked completed


def test_run_gui_first_run_cancelled_exits_without_marking_or_opening_window(
    qapp, catalog: Catalog, tmp_path: Path, monkeypatch
) -> None:
    import ui.first_run as first_run
    from PySide6.QtWidgets import QDialog

    seen_reports = []
    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "user_data"))
    monkeypatch.setenv("PHOENIX_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PHOENIX_PROFILES_DIR", str(tmp_path / "profiles"))
    monkeypatch.setattr(
        first_run.FirstRunDialog,
        "exec",
        lambda self: seen_reports.append(self.report) or int(QDialog.DialogCode.Rejected),
    )
    exit_code = run_gui(
        catalog=catalog,
        options=RuntimeOptions(mode="simulate", journal_path=None),
        profiles_dir=tmp_path / "profiles",
        initial_profile=catalog.default_profile(),
        log_dir=tmp_path / "logs",
        skip_first_run=False,
        single_instance=False,
    )
    assert exit_code == 0
    assert len(seen_reports) == 1 and seen_reports[0].template_count == 50
    assert is_first_run() is True


def test_run_gui_first_run_accepted_marks_state_and_opens_window(
    qapp, catalog: Catalog, tmp_path: Path, monkeypatch
) -> None:
    import ui.first_run as first_run
    from PySide6.QtWidgets import QDialog

    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "user_data"))
    monkeypatch.setenv("PHOENIX_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PHOENIX_PROFILES_DIR", str(tmp_path / "profiles"))
    monkeypatch.setattr(
        first_run.FirstRunDialog,
        "exec",
        lambda self: int(QDialog.DialogCode.Accepted),
    )
    exit_code = run_gui(
        catalog=catalog,
        options=RuntimeOptions(mode="simulate", journal_path=None),
        profiles_dir=tmp_path / "profiles",
        initial_profile=catalog.default_profile(),
        log_dir=tmp_path / "logs",
        skip_first_run=False,
        smoke_test_ms=150,
        single_instance=False,
    )
    assert exit_code == 0
    assert is_first_run() is False


def test_run_gui_language_option_is_persisted_and_used(
    qapp, catalog: Catalog, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "user_data"))
    monkeypatch.setenv("PHOENIX_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PHOENIX_PROFILES_DIR", str(tmp_path / "profiles"))
    exit_code = run_gui(
        catalog=catalog,
        options=RuntimeOptions(mode="simulate", journal_path=None),
        profiles_dir=tmp_path / "profiles",
        initial_profile=catalog.default_profile(),
        log_dir=tmp_path / "logs",
        skip_first_run=True,
        smoke_test_ms=150,
        single_instance=False,
        language="en_US",
    )
    assert exit_code == 0
    assert get_language() == "en_US"
