"""Minimal optional Roblox Open Cloud client for documented resource reads.

Endpoints used (Open Cloud v2 Universes API):
  * GET /cloud/v2/universes/{universeId}
  * GET /cloud/v2/universes/{universeId}/places/{placeId}

These endpoints read metadata only.  They cannot click, move or collect
anything in a game.  Requests require an Open Cloud API key supplied through
``ROBLOX_OPEN_CLOUD_API_KEY`` or :class:`RobloxAPIConfig`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://apis.roblox.com/cloud/v2"
API_KEY_ENV = "ROBLOX_OPEN_CLOUD_API_KEY"


class RobloxAPIError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response_body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body


@dataclass(frozen=True)
class RobloxAPIConfig:
    api_key: str | None = None
    base_url: str = DEFAULT_BASE_URL
    timeout_s: float = 5.0

    @classmethod
    def from_env(cls) -> "RobloxAPIConfig":
        return cls(api_key=os.environ.get(API_KEY_ENV) or None)

    def __post_init__(self) -> None:
        if not self.base_url.startswith("https://"):
            raise ValueError("Roblox Open Cloud base_url must use https://")
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be positive")


def _positive_id(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


class RobloxOpenCloudClient:
    """Optional read-only metadata client; no gameplay methods exist here."""

    def __init__(
        self,
        config: RobloxAPIConfig | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config or RobloxAPIConfig.from_env()
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.config.api_key:
            headers["x-api-key"] = self.config.api_key
        self._client = httpx.Client(
            base_url=self.config.base_url.rstrip("/"),
            timeout=self.config.timeout_s,
            headers=headers,
            transport=transport,
        )

    def _get(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise RobloxAPIError(f"Roblox API request failed: {exc}") from exc
        if response.status_code >= 400:
            body = response.text[:500]
            raise RobloxAPIError(
                f"Roblox API returned HTTP {response.status_code} for /{path.lstrip('/')}",
                status_code=response.status_code,
                response_body=body,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise RobloxAPIError("Roblox API returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise RobloxAPIError("Roblox API returned an unexpected JSON shape")
        return data

    def get_universe(self, universe_id: int) -> dict[str, Any]:
        """GET /cloud/v2/universes/{universeId}."""
        universe_id = _positive_id(universe_id, "universe_id")
        return self._get(f"universes/{universe_id}")

    def get_place(self, universe_id: int, place_id: int) -> dict[str, Any]:
        """GET /cloud/v2/universes/{universeId}/places/{placeId}."""
        universe_id = _positive_id(universe_id, "universe_id")
        place_id = _positive_id(place_id, "place_id")
        return self._get(f"universes/{universe_id}/places/{place_id}")

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "RobloxOpenCloudClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


__all__ = [
    "API_KEY_ENV",
    "DEFAULT_BASE_URL",
    "RobloxAPIConfig",
    "RobloxAPIError",
    "RobloxOpenCloudClient",
]
