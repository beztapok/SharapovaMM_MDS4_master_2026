"""Phase 4 Sprint 2 — Auto-resolver for low-stakes conflicts.

For conflicts of type ``category`` / ``naming`` / ``topic`` (mapped to
``AUTO_RESOLVED`` by ``conflict_severity.classify_severity``), pick the
winning side using lexicographic order on ``(authority_rank,
published_year, published_month)``. The returned dict is informational
only — for low-stakes the caller does NOT update ``chunks.deprecated_at``;
both sources stay retrievable. The decision is recorded so a curator can
revisit and override.

For high-stakes conflicts (HITL) this module is not called.

Lex order (highest precedence first):
  1. ``authority_rank`` — peer_reviewed > guideline > textbook >
     clinic_internal. NULL → clinic_internal fallback (don't let
     untagged uploads override tagged sources).
  2. ``published_year`` — newer wins. NULL → 0 (oldest).
  3. ``published_month`` — newer wins. NULL → 0 (older than any
     same-year publication with a known month).

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §6.3 + Alembic 0013
(month-granular tiebreak refinement).
"""

from __future__ import annotations

from typing import Literal, Protocol


# Higher number = higher authority. Matches the closed 4-level enum
# constrained by DB CHECK ck_documents_authority_level (Sprint 0).
AUTHORITY_RANK: dict[str, int] = {
    "peer_reviewed": 4,
    "guideline": 3,
    "textbook": 2,
    "clinic_internal": 1,
}


# Default tier when document.authority_level is NULL — treat untagged
# documents as the LOWEST authority. This protects properly-tagged
# sources from being overridden by silently un-tagged uploads.
_DEFAULT_RANK_WHEN_NULL = AUTHORITY_RANK["clinic_internal"]


Action = Literal["current", "archive"]


class _DocLike(Protocol):
    """Structural type for the resolver — accepts any object with
    ``authority_level`` + ``published_year`` + ``published_month``
    attributes (DocumentORM, Pydantic Document, test FakeDoc).
    ``published_month`` may be missing on legacy doc-like objects;
    ``_score`` defaults to 0 via ``getattr``."""
    authority_level: str | None
    published_year: int | None


def _score(doc: _DocLike) -> tuple[int, int, int]:
    """Lex comparable tuple: (rank, year, month). Higher = stronger.

    NULL month is treated as 0 — if the curator didn't bother specifying
    a month, the publication is assumed older than any same-year
    publication that DOES have a month. Defensible: «curator-supplied
    detail is authoritative».
    """
    rank = AUTHORITY_RANK.get(doc.authority_level or "", _DEFAULT_RANK_WHEN_NULL)
    year = doc.published_year or 0
    # ``getattr`` keeps backward compat with doc-like objects that
    # predate the Alembic 0013 schema refinement (e.g. older test fixtures).
    month = getattr(doc, "published_month", None) or 0
    return (rank, year, month)


def auto_resolve_low_stakes(
    existing: _DocLike,
    incoming: _DocLike,
) -> dict[str, Action]:
    """Return the bilateral resolution dict for a low-stakes conflict.

    Higher (rank, year) wins → stays ``current``; loser side gets
    ``archive``. Exact ties default to keeping the existing entry
    as current (no reason to overturn the prior decision).
    """
    e_score = _score(existing)
    i_score = _score(incoming)

    if i_score > e_score:
        return {"existing_action": "archive", "incoming_action": "current"}
    return {"existing_action": "current", "incoming_action": "archive"}
