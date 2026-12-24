"""Incremental on-screen target approach (screen-space navigation)."""

from __future__ import annotations

import math

from controller.base import Controller


class TargetNavigator:
    """Move the pointer toward a target in screen coordinates.

    The target's frame-local coordinates must be converted to screen
    coordinates (frame origin + target centre) by the caller.  Each tick the
    engine passes a freshly observed target, so the direction is continuously
    corrected as the target moves.
    """

    def __init__(
        self,
        controller: Controller,
        *,
        max_step_px: float = 240.0,
        tolerance_px: float = 12.0,
    ) -> None:
        if max_step_px <= 0:
            raise ValueError("max_step_px must be positive")
        if tolerance_px <= 0:
            raise ValueError("tolerance_px must be positive")
        self.controller = controller
        self.max_step_px = float(max_step_px)
        self.tolerance_px = float(tolerance_px)

    def step_towards(self, target_x: float, target_y: float) -> bool:
        """Perform one movement step; return True when within tolerance."""
        target_x = float(target_x)
        target_y = float(target_y)
        if not math.isfinite(target_x) or not math.isfinite(target_y):
            raise ValueError("target coordinates must be finite")
        cursor_x, cursor_y = self.controller.cursor_position()
        dx = target_x - cursor_x
        dy = target_y - cursor_y
        distance = math.hypot(dx, dy)
        if distance <= self.tolerance_px:
            return True
        step = min(self.max_step_px, distance)
        next_x = cursor_x + dx / distance * step
        next_y = cursor_y + dy / distance * step
        self.controller.move_mouse_to(next_x, next_y)
        return distance - step <= self.tolerance_px


__all__ = ["TargetNavigator"]
