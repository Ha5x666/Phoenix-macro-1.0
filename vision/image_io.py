"""Unicode-safe OpenCV image file helpers.

``cv2.imread`` / ``cv2.imwrite`` may fail on Windows when the path contains
non-ASCII characters (for example a Cyrillic user name).  Reading/writing the
encoded bytes through Python's file layer avoids that limitation.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def imread(path: Path | str, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    source = Path(path)
    try:
        data = np.fromfile(str(source), dtype=np.uint8)
    except OSError:
        return None
    if data.size == 0:
        return None
    try:
        return cv2.imdecode(data, flags)
    except cv2.error:
        return None


def imwrite(path: Path | str, image: np.ndarray) -> bool:
    target = Path(path)
    try:
        ok, buffer = cv2.imencode(target.suffix or ".png", image)
        if not ok:
            return False
        buffer.tofile(str(target))
        return True
    except (OSError, cv2.error):
        return False


__all__ = ["imread", "imwrite"]
