"""Logging setup for CLI and GUI."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_CONFIGURED = False


def configure_logging(
    *,
    verbose: bool = False,
    log_dir: Path | str | None = None,
    force: bool = False,
) -> logging.Logger:
    global _CONFIGURED
    logger = logging.getLogger("phoenix")
    if _CONFIGURED and not force:
        logger.setLevel(logging.DEBUG if verbose else logging.INFO)
        return logger
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False
    logger.handlers.clear()

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(formatter)
    logger.addHandler(console)

    if log_dir is not None:
        target = Path(log_dir)
        target.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            target / "phoenix.log",
            maxBytes=2_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG if verbose else logging.INFO)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    _CONFIGURED = True
    return logger


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name if name.startswith("phoenix") else f"phoenix.{name}")


__all__ = ["configure_logging", "get_logger"]
