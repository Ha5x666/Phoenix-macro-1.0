"""Save/load validated JSON profiles atomically."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .catalog import Catalog
from . import paths
from .models import (
    ConfigError,
    Profile,
    _require_mapping,
    normalize_profile,
    validate_profile,
)

DEFAULT_PROFILES_DIR = paths.default_profiles_dir()


class ProfileStore:
    """Persistent JSON profile store.

    Files are UTF-8 JSON.  Writes go to a temporary file in the same directory
    and are moved into place atomically to avoid half-written profiles.
    """

    def __init__(self, directory: Path | str | None = None, catalog: Catalog | None = None) -> None:
        self.directory = Path(directory) if directory is not None else paths.default_profiles_dir()
        self.catalog = catalog

    def _require_catalog(self) -> Catalog:
        if self.catalog is None:
            raise ConfigError("ProfileStore requires a Catalog for validation")
        return self.catalog

    def resolve(self, name: str) -> Path:
        candidate = Path(name)
        if candidate.suffix.lower() != ".json":
            candidate = candidate.with_suffix(".json")
        if not candidate.is_absolute():
            candidate = self.directory / candidate
        return candidate

    def save(self, profile: Profile, filename: str | None = None) -> Path:
        catalog = self._require_catalog()
        normalized = normalize_profile(profile, catalog)
        validate_profile(normalized, catalog)
        target = self.resolve(filename or profile.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(normalized.to_dict(), ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return target

    def load_file(self, path: Path | str) -> Profile:
        catalog = self._require_catalog()
        source = Path(path)
        try:
            raw = json.loads(source.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ConfigError(f"profile file not found: {source}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"cannot read profile {source}: {exc}") from exc
        raw = _require_mapping(raw, "profile")
        return self.load_dict(raw)

    def load_dict(self, raw: dict) -> Profile:
        catalog = self._require_catalog()
        profile = Profile.from_dict(raw)
        normalized = normalize_profile(profile, catalog)
        return validate_profile(normalized, catalog)

    def load(self, name: str) -> Profile:
        return self.load_file(self.resolve(name))

    def list_profiles(self) -> list[str]:
        if not self.directory.is_dir():
            return []
        return sorted(path.name for path in self.directory.glob("*.json") if path.is_file())


__all__ = ["DEFAULT_PROFILES_DIR", "ProfileStore"]
