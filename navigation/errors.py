"""Navigation exceptions."""

from __future__ import annotations


class NavigationError(RuntimeError):
    """Base navigation error."""


class RouteUnavailableError(NavigationError):
    """No permitted route exists for the selected field/method."""


class OrientationLostError(NavigationError):
    """Arrival landmark was not observed in time; motion must stop."""


class StuckError(NavigationError):
    """Target approach did not finish within the allowed time."""
