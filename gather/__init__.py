"""Gather package: observation filtering, priorities, selection, verification."""

from .priorities import (
    Candidate,
    TargetSelection,
    TargetSelector,
    anchor_cost,
    target_signature,
)
from .verifier import FrameChangeVerifier, VerificationResult

__all__ = [
    "Candidate",
    "FrameChangeVerifier",
    "TargetSelection",
    "TargetSelector",
    "VerificationResult",
    "anchor_cost",
    "target_signature",
]
