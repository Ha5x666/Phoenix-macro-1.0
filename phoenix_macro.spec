# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for a Windows one-folder build.

Build on each target OS separately (PyInstaller does not cross-compile):

    pip install pyinstaller
    pyinstaller --noconfirm phoenix_macro.spec

The spec bundles assets/, config/data/ and example profiles/.  macOS builds
use the same command and produce a POSIX executable folder; code signing and
notarisation are out of scope for the MVP.
"""

from pathlib import Path

project_root = Path(SPECPATH)

a = Analysis(
    [str(project_root / "main.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=[
        (str(project_root / "assets"), "assets"),
        (str(project_root / "config" / "data"), "config/data"),
        (str(project_root / "profiles"), "profiles"),
    ],
    hiddenimports=[
        "engine.cli",
        "engine.runtime",
        "ui.app",
        "ui.main_window",
        "controller.pynput_controller",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tests"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="phoenix-macro",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="phoenix-macro",
)
