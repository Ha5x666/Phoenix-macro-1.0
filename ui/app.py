"""PySide6 application bootstrap with single-instance guard and diagnostics."""

from __future__ import annotations

import logging
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from config import paths
from config.catalog import Catalog
from config.diagnostics import (
    build_environment_report,
    is_first_run,
    mark_first_run_completed,
)
from config.models import ConfigError, Profile
from engine.runtime import RuntimeOptions, build_runtime
from engine.single_instance import SingleInstanceLock
from telemetry.logging_setup import configure_logging

logger = logging.getLogger("phoenix.app")


def _write_crash_log(log_dir: Path, text: str) -> Path | None:
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        target = log_dir / "crash.log"
        with target.open("a", encoding="utf-8") as handle:
            handle.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n{text}\n")
        return target
    except OSError:
        return None


def _default_live_vision_factory(catalog: Catalog, profile: Profile, options: RuntimeOptions, on_snapshot, on_error):
    from engine.live_vision import LiveVisionSession

    return LiveVisionSession(
        catalog=catalog,
        profile=profile,
        region=options.region,
        frame_interval_s=0.3,
        on_snapshot=on_snapshot,
        on_error=on_error,
    )


def run_gui(
    *,
    catalog: Catalog,
    options: RuntimeOptions,
    profiles_dir: str | Path,
    initial_profile: Profile,
    log_dir: str | Path | None = None,
    verbose: bool = False,
    skip_first_run: bool = False,
    smoke_test_ms: int = 0,
    single_instance: bool = True,
    runtime_factory: Callable[[RuntimeOptions, Profile], Any] | None = None,
    live_vision_factory: Callable[..., Any] | None = None,
) -> int:
    log_path = Path(log_dir) if log_dir is not None else paths.default_logs_dir()
    configure_logging(verbose=verbose, log_dir=log_path, force=True)
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QMessageBox
    except Exception as exc:  # pragma: no cover - depends on environment
        print(f"PySide6 is not available: {exc}", file=sys.stderr)
        return 2

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Phoenix Macro")
    app.setOrganizationName("PhoenixMacro")

    lock: SingleInstanceLock | None = None
    if single_instance:
        lock = SingleInstanceLock("PhoenixMacro_GUI")
        if not lock.acquire():
            logger.warning("second GUI instance refused")
            try:
                QMessageBox.information(
                    None,
                    "Phoenix Macro",
                    "Приложение уже запущено. Закройте другое окно Phoenix Macro, чтобы не запускать "
                    "несколько экземпляров движка одновременно.",
                )
            except Exception:
                pass
            return 0

    window = None
    try:
        report = build_environment_report(catalog)
        logger.info(
            "environment: templates=%s fields=%s profiles=%s logs=%s frozen=%s",
            report.template_count,
            report.field_count,
            report.profiles_dir,
            report.logs_dir,
            report.frozen,
        )
        if not skip_first_run and is_first_run():
            from .first_run import FirstRunDialog

            dialog = FirstRunDialog(report)
            if dialog.exec() != FirstRunDialog.DialogCode.Accepted:
                logger.info("first-run dialog cancelled by user")
                return 0
            mark_first_run_completed()
            logger.info("first-run completed; Simulation offered as safe default")

        from .main_window import MainWindow

        runtime_factory = runtime_factory or (
            lambda opts, profile: build_runtime(catalog, opts, default_profile=profile)
        )
        live_factory = live_vision_factory or (
            lambda profile, opts, on_snapshot, on_error: _default_live_vision_factory(
                catalog, profile, opts, on_snapshot, on_error
            )
        )
        window = MainWindow(
            catalog,
            profiles_dir,
            runtime_factory,
            initial_profile=initial_profile,
            initial_mode=options.mode,
            live_vision_factory=live_factory,
            initial_options=options,
            environment_report=report,
        )
        window.show()
        if smoke_test_ms > 0:
            QTimer.singleShot(int(smoke_test_ms), window.close)
        exit_code = int(app.exec())
        return exit_code
    except Exception as exc:
        details = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
        logger.exception("fatal GUI error")
        crash_path = _write_crash_log(log_path, details)
        try:
            QMessageBox.critical(
                None,
                "Ошибка запуска Phoenix Macro",
                "Не удалось запустить приложение:\n"
                f"{exc}\n\nПодробности сохранены в журнале:\n{crash_path or (log_path / 'phoenix.log')}",
            )
        except Exception:
            pass
        return 2
    finally:
        if window is not None:
            try:
                window.shutdown()
            except Exception:
                logger.exception("error during window shutdown")
        if lock is not None:
            lock.release()


__all__ = ["run_gui"]
