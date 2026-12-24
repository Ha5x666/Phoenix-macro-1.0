"""Unified entry point for source runs and the PyInstaller application.

    python run.py                 # launches the GUI in safe Simulation mode
    python run.py --mode real ... # launches the GUI with the selected mode
    python run.py simulate        # CLI subcommands are passed through unchanged
    python run.py replay --frames DIR --duration 10

When PyInstaller freezes this file as ``PhoenixMacro.exe`` (windowed, no
console), calling it without arguments opens the GUI directly.
"""

from __future__ import annotations

import logging
import sys
import time
import traceback
from pathlib import Path

CLI_COMMANDS = {"gui", "simulate", "replay", "run", "probe", "catalog"}

logger = logging.getLogger("phoenix.run")


def normalize_argv(argv: list[str]) -> list[str]:
    """Map bare invocations to the GUI while preserving CLI subcommands."""
    args = [str(item) for item in argv]
    if not args:
        return ["gui", "--mode", "simulate"]
    if args[0] in CLI_COMMANDS:
        return args
    if args[0] in ("-h", "--help", "--version"):
        return ["gui", *args]
    return ["gui", *args]


def _show_fatal(message: str, details: str) -> None:
    try:
        from config import paths

        log_dir = paths.default_logs_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        crash_file = log_dir / "crash.log"
        with crash_file.open("a", encoding="utf-8") as handle:
            handle.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n{details}\n")
    except Exception:
        crash_file = None
    logger.error("fatal launcher error: %s\n%s", message, details)
    if sys.stderr is not None:
        print(f"Ошибка запуска Phoenix Macro: {message}", file=sys.stderr)
        if crash_file is not None:
            print(f"Подробности: {crash_file}", file=sys.stderr)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        _app = QApplication.instance() or QApplication(sys.argv[:1])
        QMessageBox.critical(
            None,
            "Ошибка запуска Phoenix Macro",
            f"Не удалось запустить приложение:\n{message}\n\nПодробности: {crash_file or 'см. logs'}",
        )
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    args = normalize_argv(raw_args)
    try:
        from engine.cli import main as cli_main

        return int(cli_main(args))
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else (0 if code is None else 1)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        details = traceback.format_exc()
        _show_fatal(f"{type(exc).__name__}: {exc}", details)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
