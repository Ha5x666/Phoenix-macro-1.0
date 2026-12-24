"""Route selection policy for fields and the cannon toggle."""

from __future__ import annotations

from config.models import FieldDefinition, Route

from .errors import RouteUnavailableError


def select_route(field: FieldDefinition, cannon_enabled: bool) -> Route:
    """Choose a route according to FR-01.

    * cannon enabled: prefer the configured cannon route, otherwise fall back
      to the walking route if one exists;
    * cannon disabled: only a walking route is acceptable.

    Missing required routes raise :class:`RouteUnavailableError` so the engine
    can stop before emitting any movement command.
    """
    if not field.routes:
        raise RouteUnavailableError(
            f"field '{field.id}' has neither cannon nor walking route configured"
        )
    if cannon_enabled:
        route = field.route_for("cannon")
        if route is not None:
            return route
        route = field.route_for("walk")
        if route is not None:
            return route
        raise RouteUnavailableError(
            f"field '{field.id}' has neither cannon nor walking route configured"
        )
    route = field.route_for("walk")
    if route is not None:
        return route
    raise RouteUnavailableError(
        f"field '{field.id}' has no walking route; enable cannon or configure a walking route"
    )


__all__ = ["select_route"]
