"""Frame container shared by capture, vision and engine."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class Frame:
    """One BGR game frame.

    ``origin`` is the frame's top-left position in screen coordinates.  Vision
    produces frame-local coordinates; the controller converts them to screen
    coordinates by adding ``origin``.
    """

    image: np.ndarray
    timestamp: float | None = None
    origin: tuple[int, int] = (0, 0)
    sequence: int = 0
    source: str = "unknown"
    metadata: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.image, np.ndarray):
            raise TypeError("Frame.image must be a numpy array")
        if self.image.ndim != 3 or self.image.shape[2] != 3:
            raise ValueError("Frame.image must have shape (H, W, 3) in BGR order")
        if self.image.dtype != np.uint8:
            raise ValueError("Frame.image must have dtype uint8")

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    @property
    def origin_x(self) -> int:
        return int(self.origin[0])

    @property
    def origin_y(self) -> int:
        return int(self.origin[1])
