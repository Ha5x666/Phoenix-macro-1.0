"""Filesystem paths for source runs and frozen PyInstaller builds.

The application must work independently of the current working directory:

* bundled read-only resources (``assets/``, ``config/data/fields.json``) are
  discovered next to the package or inside PyInstaller's ``_MEIPASS``;
* writable data (profiles, logs, state) lives in the user's application data
  directory for frozen builds and inside the repository for source runs.

Environment overrides (useful for tests and portable setups):
``PHOENIX_DATA_DIR``, ``PHOENIX_ASSETS_DIR``, ``PHOENIX_PROFILES_DIR``,
``PHOENIX_LOGS_DIR``, ``PHOENIX_FIELDS_FILE``.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_NAME = "PhoenixMacro"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def source_root() -> Path:
    """Repository/package root (directory containing ``config/``)."""
    return Path(__file__).resolve().parent.parent


def bundle_root() -> Path:
    """Root of bundled read-only resources (``_MEIPASS`` when frozen)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return source_root()


def executable_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return source_root()


def user_data_dir(app_name: str = APP_NAME) -> Path:
    override = os.environ.get("PHOENIX_DATA_DIR")
    if override:
        path = Path(override).expanduser()
    elif sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / app_name
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / app_name
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        path = Path(base) / "phoenix-macro"
    path.mkdir(parents=True, exist_ok=True)
    return path


def assets_dir() -> Path:
    """Find the resource directory containing PNG templates."""
    candidates: list[Path] = []
    if os.environ.get("PHOENIX_ASSETS_DIR"):
        candidates.append(Path(os.environ["PHOENIX_ASSETS_DIR"]).expanduser())
    candidates.extend(
        [
            bundle_root() / "assets",
            executable_dir() / "assets",
            source_root() / "assets",
            Path.cwd() / "assets",
        ]
    )
    seen: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_dir() and any(resolved.glob("*.png")):
            return resolved
    # Return the canonical location so error messages are meaningful.
    return candidates[0] if candidates else bundle_root() / "assets"


def fields_catalog_path() -> Path:
    override = os.environ.get("PHOENIX_FIELDS_FILE")
    if override:
        return Path(override).expanduser()
    candidates = [
        Path(__file__).resolve().parent / "data" / "fields.json",
        bundle_root() / "config" / "data" / "fields.json",
        executable_dir() / "config" / "data" / "fields.json",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def _seed_profiles(target: Path) -> None:
    """Copy example profiles into a fresh user-writable directory."""
    target.mkdir(parents=True, exist_ok=True)
    if any(target.glob("*.json")):
        return
    seeds: list[Path] = []
    if os.environ.get("PHOENIX_PROFILES_DIR"):
        seeds.append(Path(os.environ["PHOENIX_PROFILES_DIR"]).expanduser())
    seeds.append(bundle_root() / "profiles")
    seeds.append(executable_dir() / "profiles")
    for seed_dir in seeds:
        if seed_dir.is_dir():
            for source in sorted(seed_dir.glob("*.json")):
                try:
                    shutil.copyfile(source, target / source.name)
                except OSError:
                    pass
            if any(target.glob("*.json")):
                return


def default_profiles_dir() -> Path:
    """Writable profiles directory (repository for source runs, user data for EXE)."""
    override = os.environ.get("PHOENIX_PROFILES_DIR")
    if override:
        path = Path(override).expanduser()
        _seed_profiles(path)
        return path
    if is_frozen():
        path = user_data_dir() / "profiles"
        _seed_profiles(path)
        return path
    path = source_root() / "profiles"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_logs_dir() -> Path:
    override = os.environ.get("PHOENIX_LOGS_DIR")
    if override:
        path = Path(override).expanduser()
    elif is_frozen():
        path = user_data_dir() / "logs"
    else:
        path = source_root() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def state_file_path() -> Path:
    return user_data_dir() / "state.json"


__all__ = [
    "APP_NAME",
    "assets_dir",
    "bundle_root",
    "default_logs_dir",
    "default_profiles_dir",
    "executable_dir",
    "fields_catalog_path",
    "is_frozen",
    "source_root",
    "state_file_path",
    "user_data_dir",
]
