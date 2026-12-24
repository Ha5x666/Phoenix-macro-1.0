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
        if code == "capture_unavailable" and detail and detail != "capture source is unavailable":
            return f"{self.t(key)}: {detail}"
        if code and key in self._table():
            return self.t(key, detail=detail or "")
        return self.t("live.error.generic", detail=detail or str(code or ""))

    # ------------------------------------------------------------------ v0.2.2 helpers
    def journal_level_label(self, level: str) -> str:
        key = f"journal.level.{level}"
        return self.t(key) if key in self._table() else str(level).upper()

    def journal_prefix(self, level: str = "info", wall_time: float | None = None, timestamp: float | None = None) -> str:
        """Human-readable time + severity marker for journal lines."""
        time_text = ""
        if wall_time:
            import time as _time

            time_text = _time.strftime("%H:%M:%S", _time.localtime(float(wall_time)))
        elif timestamp is not None:
            time_text = f"+{float(timestamp):.3f}s"
        level_label = self.journal_level_label(level)
        if time_text:
            return f"[{time_text}] [{level_label}] "
        return f"[{level_label}] "

    def event_level(self, kind: str, data: Mapping[str, Any] | None = None) -> str:
        data = data or {}
        if kind in ("fault", "error"):
            return "error"
        if kind in ("collect_unconfirmed", "waiting_for_focus", "target_lost", "movement_no_progress", "verify_pending"):
            return "warning"
        if kind == "stopped" and data.get("emergency"):
            return "warning"
        return "info"

    def movement_reason(self, code: str | None) -> str:
        key = f"movement.reason.{code}"
        if code and key in self._table():
            return self.t(key)
        return self.t("movement_status.no_reason")

    def calibration_status_text(self, movement: Any, roi: Any) -> str:
        anchor = getattr(movement, "player_anchor", None)
        if anchor is not None and len(anchor) >= 2:
            anchor_text = self.t("calibration.anchor_set", x=float(anchor[0]), y=float(anchor[1]))
        else:
            anchor_text = self.t("calibration.anchor_unset")
        roi_text = ",".join(f"{float(v):.2f}" for v in roi) if roi is not None else self.t("calibration.anchor_unset")
        state = self.t("calibration.calibrated" if bool(getattr(movement, "calibrated", False)) else "calibration.uncalibrated")
        return self.t("calibration.status", anchor=anchor_text, roi=roi_text, state=state)

    def preflight_text(self, check: Any) -> str:
        code = str(getattr(check, "code", ""))
        status = str(getattr(check, "status", "warning"))
        detail = str(getattr(check, "detail", "") or "")
        key = f"preflight.{code}.{status}"
        if key in self._table():
            return self.t(key, detail=detail)
        return f"{code}: {detail or status}"

    def diagnostic_action_text(self, action: str) -> str:
        key = f"diag.action.{action}"
        return self.t(key) if key in self._table() else str(action)

    def diagnostic_state_text(self, phase: str) -> str:
        key = f"diag.state.{phase}"
        return self.t(key) if key in self._table() else str(phase)

    def diagnostic_result_text(self, result: Any, *, mode: str = "simulate") -> str:
        action = str(getattr(result, "action", "stop"))
        phase = str(getattr(result, "phase", "completed"))
        keys_value = getattr(result, "keys", ()) or ()
        keys_text = ", ".join(str(key) for key in keys_value) if keys_value else self.t("value.none")
        mode_key = "diag.mode.real" if mode == "real" else "diag.mode.simulate"
        action_key = "diag.action.release" if action == "stop" and mode == "simulate" else f"diag.action.{action}"
        action_text = self.t(action_key) if action_key in self._table() else self.diagnostic_action_text(action)
        return self.t(
            "diag.result",
            mode=self.t(mode_key),
            action=action_text,
            state=self.diagnostic_state_text(phase),
            keys=keys_text,
        )

    def mechanic_name(self, mechanic: str) -> str:
        key = f"mechanic.{mechanic}"
        return self.t(key) if key in self._table() else str(mechanic)

    def vision_metrics_text(self, metrics: Any) -> str:
        if metrics is None:
            return self.t("diag_metrics.idle")
        if isinstance(metrics, Mapping):
            getter = metrics.get
        else:
            getter = lambda name, default=None: getattr(metrics, name, default)  # noqa: E731
        frames = int(getter("frames", 0) or 0)
        capture_fps = float(getter("capture_fps", 0.0) or 0.0)
        process_fps = float(getter("process_fps", 0.0) or 0.0)
        process_ms = float(getter("process_ms", 0.0) or 0.0)
        resolution = getter("resolution", None)
        if resolution and len(resolution) >= 2:
            resolution_text = f"{int(resolution[0])}×{int(resolution[1])}"
        else:
            resolution_text = self.t("diag_metrics.resolution_unknown")
        if frames <= 0 and capture_fps <= 0.0 and process_ms <= 0.0:
            return self.t("diag_metrics.idle")
        return self.t(
            "label.diag_metrics",
            capture_fps=capture_fps,
            process_fps=process_fps,
            process_ms=process_ms,
            resolution=resolution_text,
            templates=int(getter("template_count", 0) or 0),
            threshold=float(getter("threshold", 0.0) or 0.0),
            detected=int(getter("detected_count", 0) or 0),
            missed=int(getter("missed_frames", 0) or 0),
        )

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
        wall_time = float(getattr(event, "wall_time", 0.0) or 0.0)
        level = self.event_level(kind, data)
        prefix = self.journal_prefix(level, wall_time=wall_time or None, timestamp=timestamp)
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
                elif data.get("single_target"):
                    outcome = str(data.get("outcome", "unconfirmed"))
                    outcome_key = f"event.outcome.{outcome}"
                    body = self.t(
                        "event.stopped_single_target",
                        outcome=self.t(outcome_key) if outcome_key in self._table() else outcome,
                    )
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
            elif kind == "field_session_started":
                field_id = str(data.get("field_id", ""))
                body = self.t(
                    "event.field_session_started",
                    field=self.field_name(field_id, str(data.get("field_name") or field_id)),
                )
            elif kind == "controller_command":
                action = str(data.get("action", "?"))
                key = str(data.get("key") or data.get("button") or "")
                phase = str(data.get("phase", ""))
                duration = data.get("duration_ms")
                duration_text = f" {float(duration):.1f} ms" if duration is not None else ""
                body = self.t(
                    "event.controller_command",
                    action=action,
                    key=key,
                    phase=phase,
                    duration=duration_text,
                )
            elif kind in ("movement_command", "movement_progress", "movement_no_progress", "target_reached"):
                movement = data.get("movement") if isinstance(data.get("movement"), Mapping) else {}
                distance = movement.get("distance")
                distance_text = f"{float(distance):.1f}" if isinstance(distance, (int, float)) else "?"
                keys_text = ", ".join(str(k) for k in (movement.get("keys") or data.get("keys") or [])) or self.t("value.none")
                if kind == "movement_command":
                    body = self.t(
                        "event.movement_command",
                        keys=keys_text,
                        pulse_ms=int(data.get("pulse_ms", 0) or 0),
                        distance=distance_text,
                    )
                elif kind == "movement_progress":
                    body = self.t("event.movement_progress", distance=distance_text)
                elif kind == "movement_no_progress":
                    body = self.t("event.movement_no_progress", distance=distance_text)
                else:
                    body = self.t(
                        "event.target_reached",
                        target=self._target_summary(data.get("target")),
                        distance=distance_text,
                    )
            elif kind == "verify_pending":
                body = self.t(
                    "event.verify_pending",
                    absent=int(data.get("absent_frames", 0)),
                    required=int(data.get("required_frames", 0)),
                )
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
