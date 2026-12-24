"""Readiness checks for real-control mode (no input is ever sent here).

The checks explain concretely why real mode can or cannot be started:

* explicit user confirmation that automation is allowed;
* a valid profile, field and route for the cannon toggle;
* a non-empty game-window title and (when window enumeration is available)
  whether a matching visible window was found;
* a valid capture region and available capture / focus / input backends.

Only ``blocked`` checks prevent launch.  ``warning`` items are shown to the
user as things to verify (for example a window title that was not found among
currently visible windows); a missing window is still caught safely at runtime
by the focus monitor.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from capture.errors import FocusMonitorError
from capture.focus import create_focus_monitor
from capture.sources import normalize_region
from config.catalog import Catalog
from config.models import ConfigError, Profile, normalize_profile, validate_profile
from navigation import RouteUnavailableError, select_route

_CHECK_ORDER = (
    "consent",
    "profile",
    "route",
    "window_title",
    "window_visible",
    "capture",
    "focus_monitor",
    "controller",
)


@dataclass(frozen=True)
class PreflightCheck:
    code: str
    status: str  # "ok" | "warning" | "blocked"
    detail: str = ""
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in ("ok", "warning", "blocked"):
            raise ValueError(f"unsupported preflight status: {self.status!r}")

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def blocking(self) -> bool:
        return self.status == "blocked"

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "status": self.status,
            "detail": self.detail,
            "params": dict(self.params),
        }


@dataclass(frozen=True)
class RealModeReadiness:
    checks: tuple[PreflightCheck, ...] = ()

    @property
    def ready(self) -> bool:
        return not any(check.blocking for check in self.checks)

    @property
    def blocking(self) -> list[PreflightCheck]:
        return [check for check in self.checks if check.blocking]

    @property
    def warnings(self) -> list[PreflightCheck]:
        return [check for check in self.checks if check.status == "warning"]

    def check(self, code: str) -> PreflightCheck | None:
        for item in self.checks:
            if item.code == code:
                return item
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "blocking": [check.code for check in self.blocking],
            "warnings": [check.code for check in self.warnings],
            "checks": [check.to_dict() for check in self.checks],
        }


def _window_titles(windows: Sequence[Any] | None) -> list[str] | None:
    if windows is None:
        return None
    titles: list[str] = []
    for item in windows:
        if isinstance(item, str):
            title = item
        else:
            title = getattr(item, "title", None)
            if title is None and isinstance(item, Mapping):
                title = item.get("title")
        if title is None:
            title = item
        text = str(title).strip()
        if text:
            titles.append(text)
    return titles


def _dep_available(packages: Mapping[str, Any] | None, module: str) -> bool:
    if packages is not None and module in packages:
        return bool(packages.get(module))
    try:
        return importlib.util.find_spec(module) is not None
    except Exception:
        return False


def check_real_mode_readiness(
    *,
    catalog: Catalog,
    profile: Profile,
    region: Any = None,
    window_title: str | None = None,
    allow_real_input: bool = False,
    windows: Sequence[Any] | None = None,
    packages: Mapping[str, Any] | None = None,
) -> RealModeReadiness:
    """Evaluate all real-mode prerequisites without touching the OS input state."""
    checks: dict[str, PreflightCheck] = {}

    checks["consent"] = PreflightCheck(
        "consent",
        "ok" if allow_real_input else "blocked",
    )

    normalized: Profile | None = None
    try:
        normalized = validate_profile(normalize_profile(profile, catalog), catalog)
        checks["profile"] = PreflightCheck("profile", "ok")
    except ConfigError as exc:
        checks["profile"] = PreflightCheck("profile", "blocked", str(exc))

    if normalized is None:
        checks["route"] = PreflightCheck("route", "blocked", "profile is invalid")
    else:
        try:
            field = catalog.field(normalized.field_id)
            route = select_route(field, normalized.cannon_enabled)
            checks["route"] = PreflightCheck("route", "ok", route.id, {"route": route.id})
        except (RouteUnavailableError, ConfigError) as exc:
            checks["route"] = PreflightCheck("route", "blocked", str(exc))

    title = (window_title or "").strip()
    checks["window_title"] = PreflightCheck(
        "window_title",
        "ok" if title else "blocked",
        title,
    )

    titles = _window_titles(windows)
    if titles is None:
        checks["window_visible"] = PreflightCheck("window_visible", "warning", "")
    elif not title:
        checks["window_visible"] = PreflightCheck("window_visible", "warning", "")
    else:
        matched = next((item for item in titles if title.casefold() in item.casefold()), None)
        if matched is not None:
            checks["window_visible"] = PreflightCheck(
                "window_visible", "ok", matched, {"title": matched}
            )
        else:
            checks["window_visible"] = PreflightCheck(
                "window_visible", "warning", title, {"title": title}
            )

    try:
        normalize_region(region)
        region_valid = True
        region_detail = ""
    except ValueError as exc:
        region_valid = False
        region_detail = str(exc)
    capture_detail = ""
    capture_blocked = not region_valid
    if not region_valid:
        capture_detail = region_detail
    elif not _dep_available(packages, "mss"):
        capture_blocked = True
        capture_detail = "mss"
    checks["capture"] = PreflightCheck(
        "capture",
        "blocked" if capture_blocked else "ok",
        capture_detail,
    )

    if not title:
        checks["focus_monitor"] = PreflightCheck("focus_monitor", "blocked", "window title is required")
    else:
        try:
            monitor = create_focus_monitor(title)
            checks["focus_monitor"] = PreflightCheck(
                "focus_monitor", "ok", getattr(monitor, "describe", lambda: "")()
            )
        except FocusMonitorError as exc:
            checks["focus_monitor"] = PreflightCheck("focus_monitor", "blocked", str(exc))
        except Exception as exc:
            checks["focus_monitor"] = PreflightCheck("focus_monitor", "blocked", str(exc))

    if _dep_available(packages, "pynput"):
        checks["controller"] = PreflightCheck("controller", "ok", "pynput")
    else:
        checks["controller"] = PreflightCheck("controller", "blocked", "pynput")

    return RealModeReadiness(checks=tuple(checks[code] for code in _CHECK_ORDER))


__all__ = [
    "PreflightCheck",
    "RealModeReadiness",
    "check_real_mode_readiness",
]
