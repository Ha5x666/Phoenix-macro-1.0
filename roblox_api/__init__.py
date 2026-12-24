"""Optional read-only Roblox Open Cloud adapter (never used for gameplay control).

Official Roblox Web/Open Cloud APIs do not provide a way to control a player
character inside an arbitrary third-party experience.  This package therefore
contains only an optional, read-only metadata client.  The engine does not
depend on it and no nonexistent robotic/gameplay endpoint is invented here.
"""

from .client import (
    API_KEY_ENV,
    DEFAULT_BASE_URL,
    RobloxAPIConfig,
    RobloxAPIError,
    RobloxOpenCloudClient,
)

__all__ = [
    "API_KEY_ENV",
    "DEFAULT_BASE_URL",
    "RobloxAPIConfig",
    "RobloxAPIError",
    "RobloxOpenCloudClient",
]
