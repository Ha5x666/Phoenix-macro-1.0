"""First-run state and environment diagnostics (no Qt imports)."""

from __future__ import annotations

import importlib
import json
import platform
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from i18n import DEFAULT_LOCALE, Translator, normalize_locale

from . import paths
from .models import ConfigError

REQUIRED_PACKAGES = ("PySide6", "cv2", "numpy", "mss")
OPTIONAL_PACKAGES = ("pynput", "httpx")


def _package_version(module_name: str) -> str | None:
    try:
        module = importlib.import_module(module_name)
    except Exception:
        return None
    version = getattr(module, "__version__", None)
    if version is None and module_name == "cv2":
        version = getattr(module, "__version__", None)
    if version is None:
        try:
            from importlib import metadata

            distribution = {"cv2": "opencv-python"}.get(module_name, module_name)
            version = metadata.version(distribution)
        except Exception:
            version = "installed"
    return str(version)


@dataclass(frozen=True)
class EnvironmentReport:
    python_version: str
    platform_name: str
    frozen: bool
    assets_dir: str
    assets_ok: bool
    template_count: int
    field_count: int
    fields_file: str
    fields_ok: bool
    profiles_dir: str
    logs_dir: str
    packages: dict[str, str | None] = field(default_factory=dict)

    @property
    def missing_required(self) -> list[str]:
        return [name for name in REQUIRED_PACKAGES if not self.packages.get(name)]

    @property
    def missing_optional(self) -> list[str]:
        return [name for name in OPTIONAL_PACKAGES if not self.packages.get(name)]

    @property
    def simulation_available(self) -> bool:
        return not self.missing_required

    @property
    def real_input_available(self) -> bool:
        return not self.missing_optional

    def localized_limitations(self, translator: Translator) -> list[str]:
        items = [
            translator.t("limitation.unverified_game"),
            translator.t("limitation.vision_unmeasured"),
            translator.t("limitation.real_restricted"),
            translator.t("limitation.no_auto_return"),
        ]
        if self.missing_optional:
            labels = ", ".join(translator.package_label(name) for name in self.missing_optional)
            items.append(translator.t("limitation.missing_optional", packages=labels))
        if self.missing_required:
            labels = ", ".join(translator.package_label(name) for name in self.missing_required)
            items.append(translator.t("limitation.missing_required", packages=labels))
        return items

    @property
    def limitations(self) -> list[str]:
        return self.localized_limitations(Translator(DEFAULT_LOCALE))

    def to_dict(self) -> dict[str, Any]:
        return {
            "python_version": self.python_version,
            "platform": self.platform_name,
            "frozen": self.frozen,
            "assets_dir": self.assets_dir,
            "assets_ok": self.assets_ok,
            "template_count": self.template_count,
            "field_count": self.field_count,
            "fields_file": self.fields_file,
            "fields_ok": self.fields_ok,
            "profiles_dir": self.profiles_dir,
            "logs_dir": self.logs_dir,
            "packages": dict(self.packages),
            "missing_required": self.missing_required,
            "missing_optional": self.missing_optional,
            "limitations": self.limitations,
        }


def build_environment_report(catalog: Any | None = None) -> EnvironmentReport:
    """Inspect resources and dependencies; never raises for missing packages."""
    assets_dir = paths.assets_dir()
    fields_file = paths.fields_catalog_path()
    template_count = 0
    field_count = 0
    assets_ok = False
    fields_ok = False
    try:
        if catalog is None:
            from .catalog import Catalog

            catalog = Catalog.load()
        template_count = len(catalog.token_order)
        field_count = len(catalog.field_order)
        assets_ok = template_count > 0
        fields_ok = field_count > 0
        assets_dir = Path(catalog.asset_dir)
    except (ConfigError, OSError, Exception):
        pass
    try:
        fields_ok = fields_ok or fields_file.is_file()
    except OSError:
        fields_ok = False
    packages = {name: _package_version(name) for name in (*REQUIRED_PACKAGES, *OPTIONAL_PACKAGES)}
    return EnvironmentReport(
        python_version=platform.python_version(),
        platform_name=platform.platform(terse=True),
        frozen=paths.is_frozen(),
        assets_dir=str(assets_dir),
        assets_ok=assets_ok,
        template_count=template_count,
        field_count=field_count,
        fields_file=str(fields_file),
        fields_ok=fields_ok,
        profiles_dir=str(paths.default_profiles_dir()),
        logs_dir=str(paths.default_logs_dir()),
        packages=packages,
    )


def _load_state() -> dict[str, Any]:
    state_file = paths.state_file_path()
    if not state_file.is_file():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    state_file = paths.state_file_path()
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(state_file.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(state_file)


def is_first_run() -> bool:
    return not bool(_load_state().get("first_run_completed"))


def mark_first_run_completed() -> None:
    state = _load_state()
    state["first_run_completed"] = True
    _save_state(state)


def last_mode() -> str | None:
    value = _load_state().get("last_mode")
    return value if value in ("simulate", "replay", "live_vision", "real") else None


def save_last_mode(mode: str) -> None:
    if mode not in ("simulate", "replay", "live_vision", "real"):
        return
    state = _load_state()
    state["last_mode"] = mode
    _save_state(state)


def get_language() -> str:
    """Saved UI language; Russian is the default on first launch/invalid values."""
    value = _load_state().get("language")
    try:
        return normalize_locale(value)
    except ValueError:
        return DEFAULT_LOCALE


def save_language(locale: str) -> str:
    normalized = normalize_locale(locale)
    state = _load_state()
    state["language"] = normalized
    _save_state(state)
    return normalized


__all__ = [
    "EnvironmentReport",
    "OPTIONAL_PACKAGES",
    "REQUIRED_PACKAGES",
    "build_environment_report",
    "get_language",
    "is_first_run",
    "last_mode",
    "mark_first_run_completed",
    "save_language",
    "save_last_mode",
]
