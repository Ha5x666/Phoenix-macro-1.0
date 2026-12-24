"""Pytest configuration. Sets Qt offscreen platform before any UI import."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from config import Catalog  # noqa: E402
from tests.helpers import MutableFocusMonitor, SimClock  # noqa: E402


@pytest.fixture(scope="session")
def catalog() -> Catalog:
    return Catalog.load()


@pytest.fixture()
def clock() -> SimClock:
    return SimClock()


@pytest.fixture()
def focus() -> MutableFocusMonitor:
    return MutableFocusMonitor(True)


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])
