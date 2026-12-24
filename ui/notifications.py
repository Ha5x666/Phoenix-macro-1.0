"""Rate-limited, duplicate-free token notifications (UI-independent)."""

from __future__ import annotations

import time
from typing import Any, Callable, Iterable


class DetectionNotifier:
    """Emit at most one notification per track id and respect a rate limit.

    Only actual detector observations are passed in; the caller supplies the
    localized display name.  A single track id is never notified twice.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        allowed_token_ids: Iterable[str] | None = None,
        min_interval_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if min_interval_s < 0:
            raise ValueError("min_interval_s must not be negative")
        self.enabled = bool(enabled)
        self.allowed_token_ids: set[str] | None = (
            set(str(item) for item in allowed_token_ids) if allowed_token_ids is not None else None
        )
        self.min_interval_s = float(min_interval_s)
        self.clock = clock
        self._seen_track_ids: set[int] = set()
        self._last_emit_at: float | None = None
        self.history: list[dict[str, Any]] = []

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def set_allowed(self, allowed_token_ids: Iterable[str] | None) -> None:
        self.allowed_token_ids = (
            set(str(item) for item in allowed_token_ids) if allowed_token_ids is not None else None
        )

    @property
    def seen_track_ids(self) -> set[int]:
        return set(self._seen_track_ids)

    def reset(self) -> None:
        self._seen_track_ids.clear()
        self._last_emit_at = None
        self.history.clear()

    def maybe_notify(
        self,
        observation: Any,
        display_name: str,
        *,
        now: float | None = None,
        notify_template: Callable[[str, int], str] | None = None,
    ) -> str | None:
        if not self.enabled:
            return None
        status = str(getattr(observation, "status", "candidate") or "candidate")
        # Notify only for reliably confirmed detections, never candidates/ambiguous/lost.
        if status != "confirmed":
            return None
        track_id = getattr(observation, "track_id", None)
        if track_id is not None:
            if int(track_id) in self._seen_track_ids:
                return None
        token_type = str(getattr(observation, "token_type", ""))
        if self.allowed_token_ids is not None and token_type not in self.allowed_token_ids:
            return None
        current = float(self.clock() if now is None else now)
        if (
            self._last_emit_at is not None
            and current - self._last_emit_at + 1e-9 < self.min_interval_s
        ):
            return None
        confidence = max(0.0, min(1.0, float(getattr(observation, "confidence", 0.0) or 0.0)))
        percent = int(round(confidence * 100.0))
        text = (
            notify_template(display_name, percent)
            if notify_template is not None
            else f"{display_name} — {percent}%"
        )
        if track_id is not None:
            self._seen_track_ids.add(int(track_id))
        self._last_emit_at = current
        self.history.append(
            {
                "track_id": int(track_id) if track_id is not None else None,
                "token_type": token_type,
                "display_name": display_name,
                "confidence": confidence,
                "text": text,
                "timestamp": current,
            }
        )
        return text


__all__ = ["DetectionNotifier"]
