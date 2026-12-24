"""Template-backed token registry and field catalog."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import (
    ConfigError,
    FieldDefinition,
    Profile,
    TokenDefinition,
    TokenSetting,
    _require_int,
    _require_mapping,
)

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ASSETS_DIR = PACKAGE_ROOT / "assets"
DEFAULT_FIELDS_PATH = Path(__file__).resolve().parent / "data" / "fields.json"


def classify_token(token_id: str) -> str:
    """Working, filename-based category.

    The category is a convenience for the GUI/registry only.  It is *not* a
    claim about real token behaviour; mechanics must be confirmed separately.
    """
    lowered = token_id.lower()
    if "bomb" in lowered:
        return "bomb"
    if "boost" in lowered:
        return "boost"
    if "mark" in lowered:
        return "mark"
    if "gift" in lowered:
        return "gift"
    if "love" in lowered:
        return "companion"
    if "fetch" in lowered:
        return "fetch"
    if lowered in {"bomb_sync", "pulse", "glob", "melody", "scratch"}:
        return "wide_effect"
    return "token"


def humanize_token_id(token_id: str) -> str:
    return " ".join(part.capitalize() for part in token_id.replace("-", "_").split("_") if part)


@dataclass(frozen=True)
class Catalog:
    asset_dir: Path
    fields: dict[str, FieldDefinition]
    tokens: dict[str, TokenDefinition]
    field_order: tuple[str, ...]
    token_order: tuple[str, ...]

    @classmethod
    def load(
        cls,
        asset_dir: Path | str | None = None,
        fields_path: Path | str | None = None,
    ) -> "Catalog":
        assets = Path(asset_dir).resolve() if asset_dir is not None else DEFAULT_ASSETS_DIR
        fields_file = Path(fields_path).resolve() if fields_path is not None else DEFAULT_FIELDS_PATH

        if not assets.is_dir():
            raise ConfigError(f"assets directory not found: {assets}")
        if not fields_file.is_file():
            raise ConfigError(f"fields catalog not found: {fields_file}")

        try:
            raw_fields = json.loads(fields_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"cannot read fields catalog {fields_file}: {exc}") from exc
        raw_fields = _require_mapping(raw_fields, "fields catalog")
        version = _require_int(raw_fields.get("schema_version", 1), "fields catalog.schema_version", minimum=1)
        if version != 1:
            raise ConfigError(f"unsupported fields catalog schema_version {version}")
        raw_list = raw_fields.get("fields")
        if not isinstance(raw_list, list) or not raw_list:
            raise ConfigError("fields catalog must contain a non-empty 'fields' list")

        fields: dict[str, FieldDefinition] = {}
        field_order: list[str] = []
        for item in raw_list:
            field = FieldDefinition.from_dict(item)
            if field.id in fields:
                raise ConfigError(f"duplicate field id '{field.id}' in fields catalog")
            fields[field.id] = field
            field_order.append(field.id)

        tokens: dict[str, TokenDefinition] = {}
        token_order: list[str] = []
        for path in sorted(assets.glob("*.png"), key=lambda p: p.name.casefold()):
            token_id = path.stem
            if not token_id or token_id in tokens:
                continue
            definition = TokenDefinition(
                id=token_id,
                label=humanize_token_id(token_id),
                asset_path=path.name,
                category=classify_token(token_id),
            )
            tokens[token_id] = definition
            token_order.append(token_id)
        if not token_order:
            raise ConfigError(f"no PNG templates found in assets directory: {assets}")

        return cls(
            asset_dir=assets,
            fields=fields,
            tokens=tokens,
            field_order=tuple(field_order),
            token_order=tuple(token_order),
        )

    def field(self, field_id: str) -> FieldDefinition:
        try:
            return self.fields[field_id]
        except KeyError as exc:
            raise ConfigError(f"unknown field '{field_id}'") from exc

    def token(self, token_id: str) -> TokenDefinition:
        try:
            return self.tokens[token_id]
        except KeyError as exc:
            raise ConfigError(f"unknown token '{token_id}'") from exc

    def token_path(self, token_id: str) -> Path:
        return self.asset_dir / self.token(token_id).asset_path

    def default_profile(
        self,
        *,
        name: str = "default",
        field_id: str | None = None,
        cannon_enabled: bool = False,
    ) -> Profile:
        selected_field = field_id or self.field_order[0]
        return Profile(
            name=name,
            field_id=selected_field,
            cannon_enabled=cannon_enabled,
            tokens=[TokenSetting(token_id, True, 50) for token_id in self.token_order],
        )

    def summary(self) -> dict[str, Any]:
        return {
            "asset_dir": str(self.asset_dir),
            "fields": len(self.field_order),
            "tokens": len(self.token_order),
            "categories": sorted({token.category for token in self.tokens.values()}),
        }


__all__ = [
    "Catalog",
    "DEFAULT_ASSETS_DIR",
    "DEFAULT_FIELDS_PATH",
    "PACKAGE_ROOT",
    "classify_token",
    "humanize_token_id",
]
