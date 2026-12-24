"""Gather package: observation filtering, priorities, selection, verification."""

from .mechanic import (
    COLLECTION_MECHANICS,
    CollectActionResult,
    CollectionMechanic,
    PointerClickMechanic,
    ProximityMechanic,
    mechanic_from_name,
)
from .priorities import (
    Candidate,
    TargetSelection,
    TargetSelector,
    anchor_cost,
    target_signature,
)
from .verifier import FrameChangeVerifier, VerificationResult

__all__ = [
    "COLLECTION_MECHANICS",
    "Candidate",
    "CollectActionResult",
    "CollectionMechanic",
    "FrameChangeVerifier",
    "PointerClickMechanic",
    "ProximityMechanic",
    "TargetSelection",
    "TargetSelector",
    "VerificationResult",
    "anchor_cost",
    "mechanic_from_name",
    "target_signature",
]
