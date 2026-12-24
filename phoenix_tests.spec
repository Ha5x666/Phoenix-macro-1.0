# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-file test runner: dist/phoenix-tests.exe (Windows).

Build on Windows:
    pyinstaller --noconfirm --clean phoenix_tests.spec

The executable bundles the test suite, assets, configuration, source packages
and their dependencies.  Run it without arguments to execute the full suite
and pause at the end, or pass pytest options (e.g. ``-q``) for CLI usage.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

project_root = Path(SPECPATH)

hiddenimports = [
    # Project packages (tests import them dynamically, so list them explicitly)
    "config",
    "capture",
    "vision",
    "gather",
    "navigation",
    "controller",
    "engine",
    "telemetry",
    "ui",
    "roblox_api",
    "controller.pynput_controller",
    # Third-party runtime dependencies used by tests
    "run",
    "cv2",
    "numpy",
    "httpx",
    "httpcore",
    "anyio",
    "mss",
    "pynput",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "shiboken6",
]
for package in (
    "config",
    "capture",
    "vision",
    "gather",
    "navigation",
    "controller",
    "engine",
    "i18n",
    "telemetry",
    "ui",
    "roblox_api",
):
    for module in collect_submodules(package):
        if module not in hiddenimports:
            hiddenimports.append(module)

# Make sure pytest's own submodules/plugins are present when collected from
# files on disk in a frozen application.
for module in collect_submodules("_pytest"):
    if module not in hiddenimports:
        hiddenimports.append(module)

datas = [
    (str(project_root / "tests"), "tests"),
    (str(project_root / "assets"), "assets"),
    (str(project_root / "config" / "data"), "config/data"),
    (str(project_root / "profiles"), "profiles"),
    (str(project_root / "pyproject.toml"), "."),
    (str(project_root / "main.py"), "."),
    (str(project_root / "start.bat"), "."),
    (str(project_root / "PhoenixMacro.spec"), "."),
]

a = Analysis(
    [str(project_root / "run_tests.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest_timeout"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="phoenix-tests",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
