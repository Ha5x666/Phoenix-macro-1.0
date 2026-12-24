# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-file Windows application build: dist/PhoenixMacro.exe.

Build on Windows:
    pyinstaller --noconfirm --clean PhoenixMacro.spec

The EXE uses the windowed bootloader (no extra console window) and bundles
assets/, config/data/ and seed profiles/.  Writable data (profiles, logs,
state) is stored in %LOCALAPPDATA%\\PhoenixMacro when frozen.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

project_root = Path(SPECPATH)

hiddenimports = []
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

datas = [
    (str(project_root / "assets"), "assets"),
    (str(project_root / "config" / "data"), "config/data"),
    (str(project_root / "profiles"), "profiles"),
]

a = Analysis(
    [str(project_root / "run.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "_pytest", "pytest_timeout", "tests"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="PhoenixMacro",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
