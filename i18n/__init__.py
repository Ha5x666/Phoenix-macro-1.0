"""Localization package: Russian (default) and English UI strings."""

from .translator import (
    DEFAULT_LOCALE,
    SUPPORTED_LOCALES,
    Translator,
    humanize_identifier,
    locale_display_name,
    normalize_locale,
)

__all__ = [
    "DEFAULT_LOCALE",
    "SUPPORTED_LOCALES",
    "Translator",
    "humanize_identifier",
    "locale_display_name",
    "normalize_locale",
]
