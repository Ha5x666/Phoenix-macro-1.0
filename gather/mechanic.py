"""Configurable collection mechanics.

The real in-game collection mechanic has **not** been confirmed on a live
server.  The MVP therefore exposes explicit, named mechanics instead of
treating cursor movement/clicking as proof of collection:

* ``pointer_click`` — illustrative approximation used by the simulation and
  the default profiles: move the pointer to the target and click.
* ``proximity`` — prepared for an approach-based mechanic: the engine performs
  no synthetic click; a collection is still only *confirmed* when the frame
  verifier observes the target leaving the frame **and** an independent scene
  change on the post-action frame.

Both mechanics always feed the same post-action verifier.  Which mechanic is
correct for the real game must be established by practical testing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from config.models import COLLECTION_MECHANICS
from controller.base import Controller

from .priorities import Candidate


@dataclass(frozen=True)
class CollectActionResult:
    """Describes the command that was sent, not a confirmed game effect."""

    mechanic: str
    action_sent: bool
    command: str
    description: str

    def to_dict(self) -> dict:
        return {
            "mechanic": self.mechanic,
            "action_sent": self.action_sent,
            "command": self.command,
            "description": self.description,
        }


@runtime_checkable
class CollectionMechanic(Protocol):
    name: str

    def perform(self, controller: Controller, target: Candidate) -> CollectActionResult: ...


class PointerClickMechanic:
    """Illustrative pointer-click approximation (not a verified game mechanic)."""

    name = "pointer_click"

    def perform(self, controller: Controller, target: Candidate) -> CollectActionResult:
        controller.click("left")
        return CollectActionResult(
            mechanic=self.name,
            action_sent=True,
            command="click:left",
            description="illustrative mouse click at the approached screen position",
        )


class ProximityMechanic:
    """Approach-based placeholder: never sends a click.

    The engine still verifies the result from post-action frames; simply
    disappearing is not treated as a confirmed collection.
    """

    name = "proximity"

    def perform(self, controller: Controller, target: Candidate) -> CollectActionResult:
        return CollectActionResult(
            mechanic=self.name,
            action_sent=False,
            command="none",
            description="approach-based mechanic: no click is sent",
        )


_MECHANICS: dict[str, type] = {
    "pointer_click": PointerClickMechanic,
    "proximity": ProximityMechanic,
}


def mechanic_from_name(name: str) -> CollectionMechanic:
    try:
        cls = _MECHANICS[name]
    except KeyError as exc:
        raise ValueError(
            f"unknown collection mechanic '{name}'; supported: {', '.join(COLLECTION_MECHANICS)}"
        ) from exc
    return cls()


__all__ = [
    "COLLECTION_MECHANICS",
    "CollectActionResult",
    "CollectionMechanic",
    "PointerClickMechanic",
    "ProximityMechanic",
    "mechanic_from_name",
]
