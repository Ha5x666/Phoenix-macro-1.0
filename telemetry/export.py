"""Diagnostics export bundle (environment, stats, vision metrics, journal)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from config import paths
from i18n import Translator


def default_diagnostics_dir() -> Path:
    directory = paths.default_logs_dir() / "diagnostics"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def default_export_path(directory: Path | str | None = None) -> Path:
    base = Path(directory) if directory is not None else default_diagnostics_dir()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    return base / f"diagnostics_{stamp}.json"


def _normalise(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _normalise(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_normalise(item) for item in value]
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            return _normalise(to_dict())
        except Exception:
            pass
    return str(value)


def build_diagnostics_bundle(
    *,
    locale: str = "ru_RU",
    environment: Any = None,
    stats: Mapping[str, Any] | None = None,
    vision: Any = None,
    journal_entries: Iterable[Mapping[str, Any]] | None = None,
    profile: Any = None,
    extra: Mapping[str, Any] | None = None,
    journal_limit: int = 5000,
) -> dict[str, Any]:
    translator = Translator(locale)
    env = _normalise(environment) if environment is not None else None
    limitations: list[str] = []
    if environment is not None and hasattr(environment, "localized_limitations"):
        try:
            limitations = list(environment.localized_limitations(translator))
        except Exception:
            limitations = []
    entries: list[dict[str, Any]] = []
    if journal_entries is not None:
        for entry in journal_entries:
            if isinstance(entry, Mapping):
                entries.append(_normalise(entry))
            else:
                entries.append({"message": str(entry)})
        if journal_limit > 0:
            entries = entries[-int(journal_limit):]
    return {
        "schema_version": 1,
        "kind": "phoenix_diagnostics_export",
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "exported_at_epoch": time.time(),
        "locale": translator.locale,
        "environment": env,
        "limitations": limitations,
        "stats": _normalise(dict(stats)) if stats is not None else None,
        "vision": _normalise(vision) if vision is not None else None,
        "profile": _normalise(profile) if profile is not None else None,
        "journal_entries": entries,
        "extra": _normalise(dict(extra)) if extra is not None else None,
    }


def export_diagnostics_bundle(
    output_path: Path | str,
    *,
    locale: str = "ru_RU",
    environment: Any = None,
    stats: Mapping[str, Any] | None = None,
    vision: Any = None,
    journal_entries: Iterable[Mapping[str, Any]] | None = None,
    profile: Any = None,
    extra: Mapping[str, Any] | None = None,
    journal_limit: int = 5000,
) -> Path:
    target = Path(output_path)
    if target.suffix.lower() != ".json":
        target = target.with_suffix(".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    bundle = build_diagnostics_bundle(
        locale=locale,
        environment=environment,
        stats=stats,
        vision=vision,
        journal_entries=journal_entries,
        profile=profile,
        extra=extra,
        journal_limit=journal_limit,
    )
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return target


__all__ = [
    "build_diagnostics_bundle",
    "default_diagnostics_dir",
    "default_export_path",
    "export_diagnostics_bundle",
]
