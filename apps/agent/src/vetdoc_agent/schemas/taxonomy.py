"""Phase 4 Sprint 5 — Pydantic DTOs for /api/agent/taxonomy-suggestions.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §3.1 + §4.4.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Kind = Literal["drug", "condition"]
SuggestionStatus = Literal["pending", "approved", "rejected", "archived"]


class TaxonomySuggestionMember(BaseModel):
    """One raw value contributing to a cluster, with provenance."""
    value: str
    count: int
    sample_chunk_ids: list[str] = Field(default_factory=list)


class TaxonomySuggestionListItem(BaseModel):
    """Compact list shape — UI list page only needs the headline info."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: Kind
    suggested_canonical: str
    approved_canonical: str | None
    status: SuggestionStatus
    member_count: int  # derived from cluster_members at serialize time
    total_occurrences: int  # sum of member.count
    source_doc_count: int  # len(source_doc_ids)
    source_run_id: UUID | None
    created_at: datetime


class TaxonomySuggestionListResponse(BaseModel):
    items: list[TaxonomySuggestionListItem]
    total: int
    limit: int
    offset: int


class TaxonomySuggestionDetail(BaseModel):
    """Full detail with all members + provenance + resolution."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: Kind
    suggested_canonical: str
    approved_canonical: str | None
    status: SuggestionStatus
    members: list[TaxonomySuggestionMember]
    source_doc_ids: list[UUID]
    source_run_id: UUID | None
    created_at: datetime
    resolved_at: datetime | None
    resolved_by: str | None
    note: str | None


# ── Request bodies ─────────────────────────────────────────────────────────


class ApproveRequest(BaseModel):
    """Approve a pending cluster, writing N aliases into the overlay.

    The curator can override ``suggested_canonical`` via ``canonical`` —
    e.g. mining proposed "cruciate ligament rupture" but the curator
    prefers the acronym "CCL rupture".

    ``members_to_alias`` is the subset of cluster members to actually
    write as aliases. By default the curator approves ALL members (the
    UI prefills this list from the cluster). When the curator unticks
    a member (e.g. "not actually the same condition"), it's removed.
    """
    model_config = ConfigDict(extra="forbid")

    canonical: str = Field(..., min_length=1, max_length=256)
    members_to_alias: list[str] = Field(..., min_length=1)
    note: str | None = Field(default=None, max_length=1000)


class RejectRequest(BaseModel):
    """Reject = curator's judgement that this cluster shouldn't alias.
    Note is REQUIRED so we can audit-trail false positives later."""
    model_config = ConfigDict(extra="forbid")

    note: str = Field(..., min_length=1, max_length=1000)


class MineRequest(BaseModel):
    """Admin endpoint body — start a mine pass.

    ``source_run_id`` is optional; when present the inserted suggestions
    link back to the ingestion run that triggered them.
    """
    model_config = ConfigDict(extra="forbid")

    since_run_id: UUID | None = None
    kind: Kind | None = None  # restrict to one kind (default: both)
    document_ids: list[UUID] | None = None  # restrict to specific docs


class MineResponse(BaseModel):
    """Stats from one mining run."""
    suggestions_inserted: int
    suggestions_skipped_duplicate: int
    clusters_analyzed: int
    chunks_scanned: int
    drug_values_unknown: int
    condition_values_unknown: int
    duration_seconds: float


class ApproveResponse(BaseModel):
    """Result of approve action."""
    suggestion: TaxonomySuggestionDetail
    aliased: int  # rows inserted into taxonomy_aliases_dynamic
    chunks_to_retag: int  # heads-up to the UI that a re-tag is queued
