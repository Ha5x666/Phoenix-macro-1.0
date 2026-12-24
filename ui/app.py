"""PySide6 application bootstrap."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from config.catalog import Catalog
from config.models import ConfigError, Profile
from engine.runtime import RuntimeOptions, build_runtime
from telemetry.logging_setup import configure_logging


def run_gui(
    *,
    catalog: Catalog,
    options: RuntimeOptions,
    profiles_dir: str | Path,
    initial_profile: Profile,
    log_dir: str | Path | None = None,
    verbose: bool = False,
) -> int:
    configure_logging(verbose=verbose, log_dir=log_dir)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
    except Exception as exc:  # pragma: no cover - depends on environment
        print(f"PySide6 is not available: {exc}", file=sys.stderr)
        return 2

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Phoenix Bees Farm Macro")

    try:
        bundle = build_runtime(catalog, options, default_profile=initial_profile)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        try:
            QMessageBox.critical(None, "Ошибка запуска", str(exc))
        except Exception:
            pass
        return 2

    from .main_window import MainWindow

    window = MainWindow(catalog, bundle, profiles_dir, initial_profile)
    window.show()
    try:
        exit_code = int(app.exec())
    finally:
        window.shutdown()
    return exit_code


__all__ = ["run_gui"]
