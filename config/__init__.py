"""Configuration package: models, template-backed catalog, profile storage."""

from .catalog import Catalog, classify_token, humanize_token_id
from .models import (
    ConfigError,
    FieldDefinition,
    MovementSettings,
    Profile,
    Route,
    RouteStep,
    SCHEMA_VERSION,
    TokenDefinition,
    TokenSetting,
    normalize_profile,
    validate_profile,
)
from .profile_store import ProfileStore

__all__ = [
    "Catalog",
    "ConfigError",
    "FieldDefinition",
    "MovementSettings",
    "Profile",
    "ProfileStore",
    "Route",
    "RouteStep",
    "SCHEMA_VERSION",
    "TokenDefinition",
    "TokenSetting",
    "classify_token",
    "humanize_token_id",
    "normalize_profile",
    "validate_profile",
]
