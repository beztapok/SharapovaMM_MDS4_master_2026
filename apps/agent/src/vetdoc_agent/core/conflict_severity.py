"""Phase 4 Sprint 2 — Conflict severity classifier.

Closed mapping from conflict type to severity tier. The tier decides
whether the conflict is auto-resolved (low-stakes admin mismatches)
or routed to a human curator (medical safety).

Unknown types default to HITL_REQUIRED — safety-first; never silently
auto-resolve a category we don't yet recognise.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §6.1.
"""

from __future__ import annotations

from typing import Literal


SeverityTier = Literal["HITL_REQUIRED", "AUTO_RESOLVED"]


SEVERITY_BY_TYPE: dict[str, SeverityTier] = {
    # Medical-safety critical — curator must decide.
    "dose": "HITL_REQUIRED",
    "contradict": "HITL_REQUIRED",
    "interaction": "HITL_REQUIRED",
    # Admin mismatches — auto-resolve by (authority, year) lex order.
    "category": "AUTO_RESOLVED",
    "naming": "AUTO_RESOLVED",
    "topic": "AUTO_RESOLVED",
}


def classify_severity(conflict_type: str) -> SeverityTier:
    """Return tier for given conflict type. Unknown → HITL_REQUIRED.

    The conservative fallback is intentional: introducing a new conflict
    type without a severity decision would otherwise silently auto-resolve
    cases that may need clinical review.
    """
    return SEVERITY_BY_TYPE.get(conflict_type, "HITL_REQUIRED")
