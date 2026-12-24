"""Data models and validation for Bees Farm profiles, fields and routes.

All models are plain dataclasses so that profiles can be serialised to JSON
without any framework dependency.  Validation is explicit: a profile that can
be loaded is safe to hand to the engine.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

SCHEMA_VERSION = 1
ROUTE_METHODS = ("walk", "cannon")
ROUTE_ACTIONS = ("tap", "hold", "wait", "click")
COLLECTION_MECHANICS = ("pointer_click", "proximity")


class ConfigError(ValueError):
    """Raised when a profile/catalog file is malformed or invalid."""


def _require_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{name} must be a JSON object")
    return value


def _require_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} must be a non-empty string")
    return value


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be a boolean")
    return value


def _require_int(value: Any, name: str, minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be <= {maximum}")
    return value


def _require_number(value: Any, name: str, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ConfigError(f"{name} must be finite")
    if minimum is not None and number < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    if maximum is not None and number > maximum:
        raise ConfigError(f"{name} must be <= {maximum}")
    return number


@dataclass(frozen=True)
class RouteStep:
    """One atomic input step of an illustrative/configured route.

    Actions:
      * ``tap``   — press and release ``key``;
      * ``hold``  — hold ``key`` for ``duration_ms``;
      * ``wait``  — do nothing for ``duration_ms``;
      * ``click`` — click the configured mouse button.
    """

    action: str
    key: str | None = None
    duration_ms: int = 0
    button: str = "left"
    description: str = ""

    def __post_init__(self) -> None:
        if self.action not in ROUTE_ACTIONS:
            raise ConfigError(f"route step action must be one of {ROUTE_ACTIONS}")
        if self.action in ("tap", "hold"):
            if not isinstance(self.key, str) or not self.key:
                raise ConfigError(f"route step '{self.action}' requires a key")
        if self.action in ("hold", "wait"):
            if not isinstance(self.duration_ms, int) or isinstance(self.duration_ms, bool) or self.duration_ms <= 0:
                raise ConfigError(f"route step '{self.action}' requires positive duration_ms")
        if self.action == "click" and self.button not in ("left", "right", "middle"):
            raise ConfigError("click button must be left, right or middle")

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "key": self.key,
            "duration_ms": self.duration_ms,
            "button": self.button,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RouteStep":
        data = _require_mapping(data, "route step")
        action = _require_str(data.get("action"), "route step.action")
        key = data.get("key")
        if key is not None and (not isinstance(key, str) or not key):
            raise ConfigError("route step.key must be a non-empty string or null")
        duration = _require_int(data.get("duration_ms", 0), "route step.duration_ms", minimum=0)
        button = data.get("button", "left")
        _require_str(button, "route step.button")
        description = data.get("description", "")
        if not isinstance(description, str):
            raise ConfigError("route step.description must be a string")
        return cls(
            action=action,
            key=key,
            duration_ms=duration,
            button=button,
            description=description,
        )


@dataclass(frozen=True)
class Route:
    id: str
    method: str
    steps: tuple[RouteStep, ...] = ()
    arrival_landmark: str | None = None
    arrival_timeout_ms: int = 12000
    description: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ConfigError("route.id must be a non-empty string")
        if self.method not in ROUTE_METHODS:
            raise ConfigError(f"route.method must be one of {ROUTE_METHODS}")
        if not isinstance(self.steps, tuple):
            object.__setattr__(self, "steps", tuple(self.steps))
        if self.arrival_landmark is not None and (
            not isinstance(self.arrival_landmark, str) or not self.arrival_landmark.strip()
        ):
            raise ConfigError("route.arrival_landmark must be a non-empty string or null")
        if (
            isinstance(self.arrival_timeout_ms, bool)
            or not isinstance(self.arrival_timeout_ms, int)
            or self.arrival_timeout_ms <= 0
        ):
            raise ConfigError("route.arrival_timeout_ms must be a positive integer")
        if not isinstance(self.description, str):
            raise ConfigError("route.description must be a string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "method": self.method,
            "steps": [step.to_dict() for step in self.steps],
            "arrival_landmark": self.arrival_landmark,
            "arrival_timeout_ms": self.arrival_timeout_ms,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Route":
        data = _require_mapping(data, "route")
        raw_steps = data.get("steps", [])
        if not isinstance(raw_steps, list):
            raise ConfigError("route.steps must be a list")
        steps = tuple(RouteStep.from_dict(item) for item in raw_steps)
        arrival_landmark = data.get("arrival_landmark")
        if arrival_landmark is not None and (not isinstance(arrival_landmark, str) or not arrival_landmark):
            raise ConfigError("route.arrival_landmark must be a non-empty string or null")
        timeout = _require_int(data.get("arrival_timeout_ms", 12000), "route.arrival_timeout_ms", minimum=1)
        description = data.get("description", "")
        if not isinstance(description, str):
            raise ConfigError("route.description must be a string")
        return cls(
            id=_require_str(data.get("id"), "route.id"),
            method=_require_str(data.get("method"), "route.method"),
            steps=steps,
            arrival_landmark=arrival_landmark,
            arrival_timeout_ms=timeout,
            description=description,
        )


@dataclass(frozen=True)
class FieldDefinition:
    id: str
    name: str
    description: str = ""
    routes: tuple[Route, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ConfigError("field.id must be a non-empty string")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ConfigError("field.name must be a non-empty string")
        if not isinstance(self.routes, tuple):
            object.__setattr__(self, "routes", tuple(self.routes))
        seen_ids: set[str] = set()
        seen_methods: set[str] = set()
        for route in self.routes:
            if route.id in seen_ids:
                raise ConfigError(f"duplicate route id '{route.id}' in field '{self.id}'")
            seen_ids.add(route.id)
            if route.method in seen_methods:
                raise ConfigError(f"field '{self.id}' defines more than one '{route.method}' route")
            seen_methods.add(route.method)

    def route_for(self, method: str) -> Route | None:
        for route in self.routes:
            if route.method == method:
                return route
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "routes": [route.to_dict() for route in self.routes],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FieldDefinition":
        data = _require_mapping(data, "field")
        raw_routes = data.get("routes", [])
        if not isinstance(raw_routes, list):
            raise ConfigError("field.routes must be a list")
        routes = tuple(Route.from_dict(item) for item in raw_routes)
        description = data.get("description", "")
        if not isinstance(description, str):
            raise ConfigError("field.description must be a string")
        return cls(
            id=_require_str(data.get("id"), "field.id"),
            name=_require_str(data.get("name"), "field.name"),
            description=description,
            routes=routes,
        )


@dataclass(frozen=True)
class TokenDefinition:
    """An object template loaded from ``assets/``.

    ``category`` is a working classification derived from the template file
    name.  It is intentionally not a claim about real in-game effects.
    """

    id: str
    label: str
    asset_path: str
    category: str = "token"


def _parse_normalized_pair(value: Any, name: str) -> tuple[float, float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ConfigError(f"{name} must be [x, y] normalized or null")
    x = _require_number(value[0], f"{name}[0]", minimum=0.0, maximum=1.0)
    y = _require_number(value[1], f"{name}[1]", minimum=0.0, maximum=1.0)
    return (x, y)


def _require_rect(value: Any, name: str) -> tuple[float, float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ConfigError(f"{name} must be [x, y, width, height] normalized")
    x = _require_number(value[0], f"{name}[0]", minimum=0.0, maximum=1.0)
    y = _require_number(value[1], f"{name}[1]", minimum=0.0, maximum=1.0)
    width = _require_number(value[2], f"{name}[2]", minimum=0.01, maximum=1.0)
    height = _require_number(value[3], f"{name}[3]", minimum=0.01, maximum=1.0)
    if x + width > 1.0 + 1e-9 or y + height > 1.0 + 1e-9:
        raise ConfigError(f"{name} must stay within normalized frame bounds 0..1")
    return (x, y, width, height)


@dataclass(frozen=True)
class MovementSettings:
    """Calibrated CV-guided character movement settings.

    ``calibrated=False`` / ``player_anchor=None`` is the safe default: real
    movement refuses to send movement keys until the user calibrates the
    player's on-screen anchor and confirms the screen-relative key mapping in
    an allowed environment.
    """

    calibrated: bool = False
    player_anchor: tuple[float, float] | None = None
    camera_heading: str = "screen_relative"
    arrive_radius_px: float = 70.0
    arrive_confirm_frames: int = 2
    pulse_ms: int = 180
    max_pulses: int = 20
    stuck_after_pulses: int = 5
    min_progress_px: float = 4.0
    approach_timeout_ms: int = 8000

    def __post_init__(self) -> None:
        _require_bool(self.calibrated, "movement.calibrated")
        if self.player_anchor is not None:
            _require_rect([self.player_anchor[0], self.player_anchor[1], 0.01, 0.01], "movement.player_anchor")
        if self.camera_heading not in ("screen_relative",):
            raise ConfigError("movement.camera_heading must be 'screen_relative' after calibration")
        _require_number(self.arrive_radius_px, "movement.arrive_radius_px", minimum=5.0, maximum=1000.0)
        _require_int(self.arrive_confirm_frames, "movement.arrive_confirm_frames", minimum=1, maximum=30)
        _require_int(self.pulse_ms, "movement.pulse_ms", minimum=20, maximum=5000)
        _require_int(self.max_pulses, "movement.max_pulses", minimum=1, maximum=500)
        _require_int(self.stuck_after_pulses, "movement.stuck_after_pulses", minimum=1, maximum=100)
        _require_number(self.min_progress_px, "movement.min_progress_px", minimum=0.0, maximum=1000.0)
        _require_int(self.approach_timeout_ms, "movement.approach_timeout_ms", minimum=100)

    def to_dict(self) -> dict[str, Any]:
        return {
            "calibrated": self.calibrated,
            "player_anchor": list(self.player_anchor) if self.player_anchor is not None else None,
            "camera_heading": self.camera_heading,
            "arrive_radius_px": self.arrive_radius_px,
            "arrive_confirm_frames": self.arrive_confirm_frames,
            "pulse_ms": self.pulse_ms,
            "max_pulses": self.max_pulses,
            "stuck_after_pulses": self.stuck_after_pulses,
            "min_progress_px": self.min_progress_px,
            "approach_timeout_ms": self.approach_timeout_ms,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "MovementSettings":
        if data is None:
            return cls()
        data = _require_mapping(data, "movement")
        anchor = _parse_normalized_pair(data.get("player_anchor"), "movement.player_anchor")
        return cls(
            calibrated=_require_bool(data.get("calibrated", False), "movement.calibrated"),
            player_anchor=anchor,
            camera_heading=_require_str(data.get("camera_heading", "screen_relative"), "movement.camera_heading"),
            arrive_radius_px=_require_number(data.get("arrive_radius_px", 70.0), "movement.arrive_radius_px", minimum=5.0, maximum=1000.0),
            arrive_confirm_frames=_require_int(data.get("arrive_confirm_frames", 2), "movement.arrive_confirm_frames", minimum=1, maximum=30),
            pulse_ms=_require_int(data.get("pulse_ms", 180), "movement.pulse_ms", minimum=20, maximum=5000),
            max_pulses=_require_int(data.get("max_pulses", 20), "movement.max_pulses", minimum=1, maximum=500),
            stuck_after_pulses=_require_int(data.get("stuck_after_pulses", 5), "movement.stuck_after_pulses", minimum=1, maximum=100),
            min_progress_px=_require_number(data.get("min_progress_px", 4.0), "movement.min_progress_px", minimum=0.0, maximum=1000.0),
            approach_timeout_ms=_require_int(data.get("approach_timeout_ms", 8000), "movement.approach_timeout_ms", minimum=100),
        )


@dataclass
class TokenSetting:
    token_type: str
    enabled: bool = True
    priority: int = 50

    def __post_init__(self) -> None:
        if not isinstance(self.token_type, str) or not self.token_type.strip():
            raise ConfigError("token_type must be a non-empty string")
        if not isinstance(self.enabled, bool):
            raise ConfigError("token enabled must be a boolean")
        if isinstance(self.priority, bool) or not isinstance(self.priority, int):
            raise ConfigError("token priority must be an integer")
        if not 0 <= self.priority <= 100:
            raise ConfigError("token priority must be within 0..100")

    def to_dict(self) -> dict[str, Any]:
        return {"token_type": self.token_type, "enabled": self.enabled, "priority": self.priority}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TokenSetting":
        data = _require_mapping(data, "token setting")
        return cls(
            token_type=_require_str(data.get("token_type"), "token_setting.token_type"),
            enabled=_require_bool(data.get("enabled", True), "token_setting.enabled"),
            priority=_require_int(data.get("priority", 50), "token_setting.priority", minimum=0, maximum=100),
        )


@dataclass
class Profile:
    name: str = "default"
    schema_version: int = SCHEMA_VERSION
    field_id: str = "pine_field"
    cannon_enabled: bool = False
    tokens: list[TokenSetting] = field(default_factory=list)
    confidence_threshold: float = 0.90
    stale_after_ms: int = 1000
    switch_margin: int = 5
    min_switch_interval_ms: int = 800
    detection_scales: list[float] = field(default_factory=lambda: [0.75, 1.0])
    collect_action_ms: int = 120
    verify_min_scene_change: float = 0.015
    verify_min_absence_frames: int = 1
    collection_mechanic: str = "pointer_click"
    max_collect_attempts: int = 2
    retry_cooldown_ms: int = 1000
    targeting_timeout_ms: int = 4000
    # v0.2.3 vision ROI/tracking and calibrated movement
    detection_roi: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    exclude_regions: list[tuple[float, float, float, float]] = field(default_factory=list)
    tracking_enabled: bool = True
    full_scan_interval: int = 10
    ambiguity_margin: float = 0.03
    confirm_frames: int = 2
    label_switch_frames: int = 2
    lost_ttl_frames: int = 3
    token_filter_mode: str = "all"
    token_filter_id: str | None = None
    movement: MovementSettings = field(default_factory=MovementSettings)

    def token_map(self) -> dict[str, TokenSetting]:
        return {setting.token_type: setting for setting in self.tokens}

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "field_id": self.field_id,
            "cannon_enabled": self.cannon_enabled,
            "tokens": [setting.to_dict() for setting in self.tokens],
            "detection": {
                "confidence_threshold": self.confidence_threshold,
                "stale_after_ms": self.stale_after_ms,
                "scales": list(self.detection_scales),
                "roi": list(self.detection_roi),
                "exclude_regions": [list(region) for region in self.exclude_regions],
                "tracking": self.tracking_enabled,
                "full_scan_interval": self.full_scan_interval,
                "ambiguity_margin": self.ambiguity_margin,
                "confirm_frames": self.confirm_frames,
                "label_switch_frames": self.label_switch_frames,
                "lost_ttl_frames": self.lost_ttl_frames,
                "token_filter": {
                    "mode": self.token_filter_mode,
                    "token_id": self.token_filter_id,
                },
            },
            "targeting": {
                "switch_margin": self.switch_margin,
                "min_switch_interval_ms": self.min_switch_interval_ms,
                "collect_action_ms": self.collect_action_ms,
                "max_collect_attempts": self.max_collect_attempts,
                "retry_cooldown_ms": self.retry_cooldown_ms,
                "targeting_timeout_ms": self.targeting_timeout_ms,
            },
            "verification": {
                "min_scene_change": self.verify_min_scene_change,
                "min_absence_frames": self.verify_min_absence_frames,
            },
            "collection": {
                "mechanic": self.collection_mechanic,
            },
            "movement": self.movement.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Profile":
        data = _require_mapping(data, "profile")
        schema_version = _require_int(data.get("schema_version", SCHEMA_VERSION), "schema_version", minimum=1)
        if schema_version != SCHEMA_VERSION:
            raise ConfigError(
                f"unsupported profile schema_version {schema_version}; expected {SCHEMA_VERSION}"
            )
        raw_tokens = data.get("tokens", [])
        if not isinstance(raw_tokens, list):
            raise ConfigError("profile.tokens must be a list")
        tokens = [TokenSetting.from_dict(item) for item in raw_tokens]

        detection = data.get("detection", {})
        detection = _require_mapping(detection, "profile.detection")
        targeting = data.get("targeting", {})
        targeting = _require_mapping(targeting, "profile.targeting")
        verification = data.get("verification", {})
        verification = _require_mapping(verification, "profile.verification")
        collection = data.get("collection", {})
        collection = _require_mapping(collection, "profile.collection")

        raw_roi = detection.get("roi", [0.0, 0.0, 1.0, 1.0])
        detection_roi = _require_rect(raw_roi, "detection.roi")
        raw_exclude = detection.get("exclude_regions", [])
        if not isinstance(raw_exclude, list):
            raise ConfigError("detection.exclude_regions must be a list")
        exclude_regions = [
            _require_rect(item, f"detection.exclude_regions[{index}]")
            for index, item in enumerate(raw_exclude)
        ]
        raw_scales = detection.get("scales", [0.75, 1.0])
        if not isinstance(raw_scales, list) or not raw_scales:
            raise ConfigError("detection.scales must be a non-empty list of numbers")
        scales = [
            _require_number(item, "detection.scales[]", minimum=0.05, maximum=4.0)
            for item in raw_scales
        ]

        return cls(
            name=_require_str(data.get("name", "default"), "profile.name"),
            schema_version=schema_version,
            field_id=_require_str(data.get("field_id"), "profile.field_id"),
            cannon_enabled=_require_bool(data.get("cannon_enabled", False), "profile.cannon_enabled"),
            tokens=tokens,
            confidence_threshold=_require_number(
                detection.get("confidence_threshold", 0.90),
                "detection.confidence_threshold",
                minimum=0.0,
                maximum=1.0,
            ),
            stale_after_ms=_require_int(
                detection.get("stale_after_ms", 1000), "detection.stale_after_ms", minimum=1
            ),
            switch_margin=_require_int(
                targeting.get("switch_margin", 5), "targeting.switch_margin", minimum=0, maximum=100
            ),
            min_switch_interval_ms=_require_int(
                targeting.get("min_switch_interval_ms", 800),
                "targeting.min_switch_interval_ms",
                minimum=0,
            ),
            detection_scales=scales,
            collect_action_ms=_require_int(
                targeting.get("collect_action_ms", 120), "targeting.collect_action_ms", minimum=0
            ),
            max_collect_attempts=_require_int(
                targeting.get("max_collect_attempts", 2), "targeting.max_collect_attempts", minimum=1
            ),
            retry_cooldown_ms=_require_int(
                targeting.get("retry_cooldown_ms", 1000), "targeting.retry_cooldown_ms", minimum=0
            ),
            targeting_timeout_ms=_require_int(
                targeting.get("targeting_timeout_ms", 4000), "targeting.targeting_timeout_ms", minimum=1
            ),
            verify_min_scene_change=_require_number(
                verification.get("min_scene_change", 0.015),
                "verification.min_scene_change",
                minimum=0.0,
                maximum=1.0,
            ),
            verify_min_absence_frames=_require_int(
                verification.get("min_absence_frames", 1),
                "verification.min_absence_frames",
                minimum=1,
                maximum=30,
            ),
            collection_mechanic=_require_str(
                collection.get("mechanic", "pointer_click"), "collection.mechanic"
            ),
            detection_roi=detection_roi,
            exclude_regions=exclude_regions,
            tracking_enabled=_require_bool(detection.get("tracking", True), "detection.tracking"),
            full_scan_interval=_require_int(
                detection.get("full_scan_interval", 10), "detection.full_scan_interval", minimum=1, maximum=120
            ),
            ambiguity_margin=_require_number(
                detection.get("ambiguity_margin", 0.03), "detection.ambiguity_margin", minimum=0.0, maximum=0.5
            ),
            confirm_frames=_require_int(
                detection.get("confirm_frames", 2), "detection.confirm_frames", minimum=1, maximum=30
            ),
            label_switch_frames=_require_int(
                detection.get("label_switch_frames", 2), "detection.label_switch_frames", minimum=1, maximum=30
            ),
            lost_ttl_frames=_require_int(
                detection.get("lost_ttl_frames", 3), "detection.lost_ttl_frames", minimum=0, maximum=60
            ),
            token_filter_mode=str(
                _require_mapping(detection.get("token_filter", {}), "detection.token_filter").get("mode", "all")
            ),
            token_filter_id=(
                _require_mapping(detection.get("token_filter", {}), "detection.token_filter").get("token_id")
            ),
            movement=MovementSettings.from_dict(data.get("movement")),
        )

    def copy(self) -> "Profile":
        """Return a deep-enough copy safe to mutate in the GUI."""
        return Profile.from_dict(self.to_dict())


def normalize_profile(profile: Profile, catalog: Any) -> Profile:
    """Return a copy of ``profile`` with all current catalog tokens present.

    Existing user settings are kept.  New templates added to ``assets/`` are
    appended with neutral defaults (enabled, priority 50), so extending the
    template library does not require changing application code.
    """
    known = set(catalog.tokens)
    seen: set[str] = set()
    normalized_tokens: list[TokenSetting] = []
    source = {setting.token_type: setting for setting in profile.tokens}
    for token_id in catalog.token_order:
        seen.add(token_id)
        current = source.get(token_id)
        if current is not None:
            normalized_tokens.append(TokenSetting(token_id, current.enabled, current.priority))
        else:
            normalized_tokens.append(TokenSetting(token_id, enabled=True, priority=50))
    for setting in profile.tokens:
        if setting.token_type in known and setting.token_type not in seen:
            normalized_tokens.append(setting)
            seen.add(setting.token_type)
        elif setting.token_type not in known:
            # Preserve unknown entries so validation can report them rather
            # than silently dropping user data.
            normalized_tokens.append(setting)
    return Profile(
        name=profile.name,
        schema_version=profile.schema_version,
        field_id=profile.field_id,
        cannon_enabled=profile.cannon_enabled,
        tokens=normalized_tokens,
        confidence_threshold=profile.confidence_threshold,
        stale_after_ms=profile.stale_after_ms,
        switch_margin=profile.switch_margin,
        min_switch_interval_ms=profile.min_switch_interval_ms,
        detection_scales=list(profile.detection_scales),
        collect_action_ms=profile.collect_action_ms,
        verify_min_scene_change=profile.verify_min_scene_change,
        verify_min_absence_frames=profile.verify_min_absence_frames,
        collection_mechanic=profile.collection_mechanic,
        max_collect_attempts=profile.max_collect_attempts,
        retry_cooldown_ms=profile.retry_cooldown_ms,
        targeting_timeout_ms=profile.targeting_timeout_ms,
        detection_roi=tuple(profile.detection_roi),
        exclude_regions=[tuple(region) for region in profile.exclude_regions],
        tracking_enabled=bool(profile.tracking_enabled),
        full_scan_interval=int(profile.full_scan_interval),
        ambiguity_margin=profile.ambiguity_margin,
        confirm_frames=profile.confirm_frames,
        label_switch_frames=profile.label_switch_frames,
        lost_ttl_frames=profile.lost_ttl_frames,
        token_filter_mode=profile.token_filter_mode,
        token_filter_id=profile.token_filter_id,
        movement=profile.movement,
    )


def validate_profile(profile: Profile, catalog: Any | None = None) -> Profile:
    """Validate profile values; raise :class:`ConfigError` on any problem."""
    if not isinstance(profile, Profile):
        raise ConfigError("profile must be a Profile instance")
    _require_str(profile.name, "profile.name")
    if profile.schema_version != SCHEMA_VERSION:
        raise ConfigError(
            f"unsupported profile schema_version {profile.schema_version}; expected {SCHEMA_VERSION}"
        )
    _require_str(profile.field_id, "profile.field_id")
    _require_bool(profile.cannon_enabled, "profile.cannon_enabled")

    seen: set[str] = set()
    for setting in profile.tokens:
        if not isinstance(setting, TokenSetting):
            raise ConfigError("profile.tokens must contain TokenSetting entries")
        # Re-run dataclass validation in case fields were mutated after init.
        TokenSetting(setting.token_type, setting.enabled, setting.priority)
        if setting.token_type in seen:
            raise ConfigError(f"duplicate token setting '{setting.token_type}'")
        seen.add(setting.token_type)

    _require_number(profile.confidence_threshold, "confidence_threshold", minimum=0.0, maximum=1.0)
    _require_int(profile.stale_after_ms, "stale_after_ms", minimum=1)
    _require_int(profile.switch_margin, "switch_margin", minimum=0, maximum=100)
    _require_int(profile.min_switch_interval_ms, "min_switch_interval_ms", minimum=0)
    if not isinstance(profile.detection_scales, Sequence) or isinstance(profile.detection_scales, (str, bytes)):
        raise ConfigError("detection_scales must be a non-empty sequence")
    if len(profile.detection_scales) == 0:
        raise ConfigError("detection_scales must not be empty")
    for scale in profile.detection_scales:
        _require_number(scale, "detection_scales[]", minimum=0.05, maximum=4.0)
    _require_int(profile.collect_action_ms, "collect_action_ms", minimum=0)
    _require_number(profile.verify_min_scene_change, "verify_min_scene_change", minimum=0.0, maximum=1.0)
    _require_int(profile.verify_min_absence_frames, "verify_min_absence_frames", minimum=1, maximum=30)
    if not isinstance(profile.collection_mechanic, str) or profile.collection_mechanic not in COLLECTION_MECHANICS:
        raise ConfigError(f"collection_mechanic must be one of {COLLECTION_MECHANICS}")
    profile.detection_roi = _require_rect(profile.detection_roi, "detection_roi")
    if not isinstance(profile.exclude_regions, list):
        raise ConfigError("exclude_regions must be a list")
    profile.exclude_regions = [
        _require_rect(region, f"exclude_regions[{index}]")
        for index, region in enumerate(profile.exclude_regions)
    ]
    _require_bool(profile.tracking_enabled, "tracking_enabled")
    _require_int(profile.full_scan_interval, "full_scan_interval", minimum=1, maximum=120)
    _require_number(profile.ambiguity_margin, "ambiguity_margin", minimum=0.0, maximum=0.5)
    _require_int(profile.confirm_frames, "confirm_frames", minimum=1, maximum=30)
    _require_int(profile.label_switch_frames, "label_switch_frames", minimum=1, maximum=30)
    _require_int(profile.lost_ttl_frames, "lost_ttl_frames", minimum=0, maximum=60)
    if profile.token_filter_mode not in ("all", "single"):
        raise ConfigError("token_filter_mode must be 'all' or 'single'")
    if profile.token_filter_id is not None and (
        not isinstance(profile.token_filter_id, str) or not profile.token_filter_id.strip()
    ):
        raise ConfigError("token_filter_id must be a non-empty string or null")
    if profile.token_filter_mode == "single":
        if not profile.token_filter_id:
            raise ConfigError("token_filter_id is required when token_filter_mode is 'single'")
        if catalog is not None and profile.token_filter_id not in catalog.tokens:
            raise ConfigError(f"unknown token_filter_id '{profile.token_filter_id}'")
    if not isinstance(profile.movement, MovementSettings):
        raise ConfigError("movement must be a MovementSettings instance")
    MovementSettings.from_dict(profile.movement.to_dict())
    _require_int(profile.max_collect_attempts, "max_collect_attempts", minimum=1)
    _require_int(profile.retry_cooldown_ms, "retry_cooldown_ms", minimum=0)
    _require_int(profile.targeting_timeout_ms, "targeting_timeout_ms", minimum=1)

    if catalog is not None:
        if profile.field_id not in catalog.fields:
            raise ConfigError(
                f"unknown field_id '{profile.field_id}'; available: {', '.join(catalog.field_order)}"
            )
        for setting in profile.tokens:
            if setting.token_type not in catalog.tokens:
                raise ConfigError(f"unknown token type '{setting.token_type}' in profile")
        if not seen:
            # An empty token list is allowed only when catalog itself has no tokens.
            if catalog.token_order:
                raise ConfigError("profile contains no token settings; normalise it with the catalog first")
    return profile


def profile_from_dict_validated(data: Mapping[str, Any], catalog: Any) -> Profile:
    """Parse a profile from JSON data, merge new catalog templates, validate."""
    return validate_profile(normalize_profile(Profile.from_dict(data), catalog), catalog)
