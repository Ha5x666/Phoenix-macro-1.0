"""Minimal PySide6 GUI package."""

from .app import run_gui
from .main_window import MainWindow

__all__ = ["MainWindow", "run_gui"]
