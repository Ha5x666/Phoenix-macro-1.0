"""Lightweight, Qt-independent localization layer."""

from __future__ import annotations

import re
from typing import Any, Mapping

from .strings import EN, RU

SUPPORTED_LOCALES: tuple[str, ...] = ("ru_RU", "en_US")
DEFAULT_LOCALE = "ru_RU"

_TRANSLATIONS: dict[str, dict[str, str]] = {"ru_RU": RU, "en_US": EN}
_ALIASES = {
    "ru": "ru_RU",
    "ru-ru": "ru_RU",
    "ru_ru": "ru_RU",
    "en": "en_US",
    "en-us": "en_US",
    "en_us": "en_US",
}
_LOCALE_AUTONYMS = {"ru_RU": "Русский", "en_US": "English"}


def normalize_locale(value: str | None) -> str:
    """Return a supported locale or raise ``ValueError``."""
    if value is None:
        raise ValueError("locale is required")
    key = str(value).strip().replace("-", "_").lower()
    normalized = _ALIASES.get(key)
    if normalized is None:
        raise ValueError(f"unsupported locale: {value!r}; supported: {', '.join(SUPPORTED_LOCALES)}")
    return normalized


def locale_display_name(locale: str) -> str:
    try:
        return _LOCALE_AUTONYMS[normalize_locale(locale)]
    except ValueError:
        return str(locale)


def humanize_identifier(identifier: str) -> str:
    return " ".join(part.capitalize() for part in str(identifier).replace("-", "_").split("_") if part) or str(identifier)


class Translator:
    def __init__(self, locale: str | None = DEFAULT_LOCALE) -> None:
        try:
            self._locale = normalize_locale(locale or DEFAULT_LOCALE)
        except ValueError:
            self._locale = DEFAULT_LOCALE

    @property
    def locale(self) -> str:
        return self._locale

    @property
    def language_name(self) -> str:
        return _LOCALE_AUTONYMS.get(self._locale, self._locale)

    def set_locale(self, locale: str) -> None:
        self._locale = normalize_locale(locale)

    def _table(self) -> dict[str, str]:
        return _TRANSLATIONS.get(self._locale, RU)

    def has(self, key: str) -> bool:
        return key in self._table() or key in RU or key in EN

    def t(self, key: str, /, **params: Any) -> str:
        table = self._table()
        text = table.get(key)
        if text is None:
            text = EN.get(key)
        if text is None:
            text = RU.get(key)
        if text is None:
            text = key
        if params:
            try:
                return text.format(**params)
            except (KeyError, IndexError, ValueError):
                return text
        return text

    # ------------------------------------------------------------------ domain names
    def token_name(self, token_id: str) -> str:
        key = f"token.{token_id}"
        if self.has(key) and key in self._table():
            return self.t(key)
        fallback = f"token.{token_id}"
        if self._locale == "en_US" and fallback in RU:
            # English token names are humanized identifiers (stable for new assets too).
            return humanize_identifier(token_id)
        if fallback in RU:
            return RU[fallback]
        return humanize_identifier(token_id)

    def category_name(self, category: str) -> str:
        key = f"category.{category}"
        return self.t(key) if key in self._table() else category

    def field_name(self, field_id: str, fallback: str | None = None) -> str:
        key = f"field.{field_id}"
        if key in self._table():
            return self.t(key)
        return fallback or field_id

    def field_description(self, field_id: str, fallback: str = "") -> str:
        # Field descriptions are not currently shown in the GUI; keep the
        # fallback from the catalog for future use.
        return fallback

    def profile_display_name(self, name: str) -> str:
        key = f"profile.{name}"
        return self.t(key) if key in self._table() else name

    def state_name(self, state: str) -> str:
        key = f"state.{state}"
        return self.t(key) if key in self._table() else str(state)

    def mode_title(self, mode: str) -> str:
        return self.t(f"mode.{mode}.title")

    def mode_hint(self, mode: str) -> str:
        return self.t(f"mode.{mode}.hint")

    def package_label(self, package: str) -> str:
        key = f"package.{package}"
        return self.t(key) if key in self._table() else package

    def route_method(self, method: str) -> str:
        key = f"route.method.{method}"
        return self.t(key) if key in self._table() else str(method)

    # ------------------------------------------------------------------ reasons / faults
    def reason_text(self, code: str | None) -> str:
        if not code:
            return self.t("reason.unknown")
        key = f"reason.{code}"
        if key in self._table():
            return self.t(key)
        fault_key = f"fault.{code}"
        if fault_key in self._table():
            return self.t(fault_key)
        return self.t("reason.unknown")

    def switch_reason(self, code: str | None) -> str:
        key = f"switch_reason.{code}"
        return self.t(key) if code and key in self._table() else self.t("switch_reason.none")

    def verification_reason(self, code: str | None) -> str:
        key = f"verification.{code}"
        return self.t(key) if code and key in self._table() else self.t("verification.unknown")

    def fault_text(self, code: str | None) -> str:
        key = f"fault.{code}"
        if code and key in self._table():
            return self.t(key)
        return self.t("fault.unknown", code=code or "?")

    def live_error_text(self, code: str | None, detail: str = "") -> str:
        key = f"live.error.{code}"
        if code and key in self._table():
            return self.t(key, detail=detail or "")
        return self.t("live.error.generic", detail=detail or str(code or ""))

    # ------------------------------------------------------------------ errors from backend
    def error_message(self, exc: BaseException | str) -> str:
        message = str(exc)
        if "no recorded frames found" in message:
            return self.t("error.no_recorded_frames")
        if "screen capture is unavailable" in message or "no recorded frames" in message:
            return self.t("error.capture_unavailable_runtime")
        if "focus monitoring" in message or "focus monitor" in message:
            return self.t("error.focus_monitor_unavailable")
        if "pynput" in message:
            return self.t("error.real_input_unavailable")
        if "real input mode is disabled" in message:
            return self.t("error.real_consent_required")
        if "real mode requires --window-title" in message:
            return self.t("error.real_window_title_required")
        field_match = re.search(r"unknown field_id '([^']+)'", message)
        if field_match:
            return self.t("error.profile_unknown_field", detail=field_match.group(1))
        token_match = re.search(r"unknown token type '([^']+)'", message)
        if token_match:
            return self.t("error.profile_unknown_token", detail=token_match.group(1))
        return self.t("error.generic", detail=message)

    def runtime_error_message(self, exc: BaseException | str) -> str:
        detail = self.error_message(exc)
        if detail == str(exc):
            return self.t("error.runtime_generic", detail=detail)
        return detail

    # ------------------------------------------------------------------ event formatting
    def _target_summary(self, target: Any) -> str:
        if not isinstance(target, Mapping):
            return self.t("value.none")
        name = self.token_name(str(target.get("token_type", "?")))
        try:
            return self.t(
                "target.summary",
                name=name,
                priority=int(target.get("priority", 0)),
                confidence=float(target.get("confidence", 0.0)),
            )
        except (TypeError, ValueError):
            return name

    def _target_name(self, target: Any) -> str:
        if not isinstance(target, Mapping):
            return self.t("value.none")
        return self.token_name(str(target.get("token_type", "?")))

    def format_event(self, event: Any) -> str:
        kind = str(getattr(event, "kind", "unknown"))
        data: Mapping[str, Any] = getattr(event, "data", {}) or {}
        state = str(getattr(event, "state", ""))
        timestamp = float(getattr(event, "timestamp", 0.0) or 0.0)
        prefix = f"[{timestamp:8.3f}] "
        try:
            if kind == "state_changed":
                body = self.t(
                    "event.state_changed",
                    **{
                        "from": self.state_name(str(data.get("from", state))),
                        "to": self.state_name(str(data.get("to", state))),
                        "reason": self.reason_text(data.get("reason")),
                    },
                )
            elif kind == "route_selected":
                field = data.get("field_id", "")
                field_name = self.field_name(str(field), str(data.get("field_name") or field))
                body = self.t(
                    "event.route_selected",
                    route=str(data.get("route_id", "—")),
                    method=self.route_method(str(data.get("route_method", ""))),
                    field=field_name,
                )
            elif kind == "navigation_started":
                body = self.t(
                    "event.navigation_started",
                    route=str(data.get("route_id", "—")),
                    method=self.route_method(str(data.get("method", ""))),
                )
            elif kind == "navigation_arrived":
                body = self.t(
                    "event.navigation_arrived_landmark"
                    if data.get("landmark_confirmed")
                    else "event.navigation_arrived_finished"
                )
            elif kind == "targets_observed":
                items = []
                for item in data.get("observations", []) or []:
                    if not isinstance(item, Mapping):
                        continue
                    name = self.token_name(str(item.get("token_type", "?")))
                    try:
                        items.append(f"{name} {float(item.get('confidence', 0.0)):.2f}")
                    except (TypeError, ValueError):
                        items.append(name)
                body = self.t(
                    "event.targets_observed",
                    count=int(data.get("count", len(items))),
                    items=", ".join(items) if items else self.t("value.none"),
                )
            elif kind == "target_selected":
                body = self.t("event.target_selected", target=self._target_summary(data.get("target")))
            elif kind == "target_switched":
                body = self.t(
                    "event.target_switched",
                    old=self._target_summary(data.get("from")),
                    new=self._target_summary(data.get("to")),
                    reason=self.switch_reason(data.get("reason")),
                )
            elif kind == "target_lost":
                body = self.t("event.target_lost", target=self._target_name(data.get("last_target")))
            elif kind == "collect_attempt":
                body = self.t(
                    "event.collect_attempt",
                    attempt=int(data.get("attempt", 0)),
                    max_attempts=int(data.get("max_attempts", 0)),
                    target=self._target_summary(data.get("target")),
                )
            elif kind == "collect_confirmed":
                body = self.t(
                    "event.collect_confirmed",
                    target=self._target_summary(data.get("target")),
                    attempt=int(data.get("attempt", 0)),
                )
            elif kind == "collect_unconfirmed":
                verification = data.get("verification") or {}
                body = self.t(
                    "event.collect_unconfirmed",
                    target=self._target_summary(data.get("target")),
                    attempt=int(data.get("attempt", 0)),
                    reason=self.verification_reason(
                        str(verification.get("reason")) if isinstance(verification, Mapping) else None
                    ),
                    suppressed=self.t("event.yes") if data.get("suppressed") else self.t("event.no"),
                )
            elif kind == "paused":
                body = self.t("event.paused", state=self.state_name(str(data.get("paused_from", ""))))
            elif kind == "resumed":
                body = self.t("event.resumed", state=self.state_name(str(data.get("resumed_to", ""))))
            elif kind == "stopped":
                if data.get("emergency"):
                    body = self.t("event.stopped_emergency", reason=self.reason_text(data.get("reason")))
                else:
                    body = self.t("event.stopped_user")
            elif kind == "fault":
                body = self.t("event.fault", fault=self.fault_text(data.get("fault")))
            elif kind == "waiting_for_focus":
                body = self.t("event.waiting_focus", grace_ms=int(data.get("grace_ms", 0)))
            elif kind == "focus_acquired":
                body = self.t("event.focus_acquired")
            elif kind == "error":
                body = self.t("event.error", message=getattr(event, "message", ""))
            else:
                # Unknown internal event kinds are mapped to a generic localized line.
                body = self.t("event.error", message=str(getattr(event, "message", kind)))
        except Exception:
            body = self.t("event.error", message=str(getattr(event, "message", kind)))
        return prefix + body


__all__ = [
    "DEFAULT_LOCALE",
    "SUPPORTED_LOCALES",
    "Translator",
    "humanize_identifier",
    "locale_display_name",
    "normalize_locale",
]
