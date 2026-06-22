"""Phase 4 Sprint 3 — Pydantic DTOs for /api/agent/conflicts.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-6.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §4.4.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


ConflictType = Literal["dose", "contradict", "interaction", "category", "naming", "topic"]
SeverityTier = Literal["HITL_REQUIRED", "AUTO_RESOLVED"]
ConflictStatus = Literal["pending", "resolved", "auto_resolved", "dismissed", "deferred"]
Action = Literal["current", "archive"]


class ConflictListItem(BaseModel):
    """Compact shape for the list endpoint — no edge props / no snapshots."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    type: ConflictType
    severity: SeverityTier
    entity_label: str
    entity_key: str
    relation_type: str
    target_label: str | None
    target_key: str | None
    existing_doc_id: UUID
    incoming_doc_id: UUID
    status: ConflictStatus
    created_at: datetime


class ConflictListResponse(BaseModel):
    items: list[ConflictListItem]
    total: int
    limit: int
    offset: int


class ConflictSideSnapshot(BaseModel):
    """One side of a conflict — what the curator needs to compare."""
    doc_id: UUID
    chunk_id: UUID
    props: dict[str, Any]


class ConflictDetail(ConflictListItem):
    """Full detail with both-side snapshots + resolution history."""
    existing: ConflictSideSnapshot
    incoming: ConflictSideSnapshot
    resolution: dict[str, Any] | None
    resolved_by: str | None
    resolved_at: datetime | None
    note: str | None


# ── Request bodies ─────────────────────────────────────────────────────────


class ResolveRequest(BaseModel):
    """Bilateral resolution body (spec §FR-6 + UC1/UC5).

    All 4 combinations of (existing_action, incoming_action) are valid:
      * archive/current — newer wins (newer-supersedes case, common)
      * current/archive — incoming is wrong/older (rare)
      * current/current — both valid alternatives (UC5)
      * archive/archive — both obsolete (rare but legitimate)
    """
    model_config = ConfigDict(extra="forbid")

    existing_action: Action
    incoming_action: Action
    note: str | None = Field(default=None, max_length=1000)


class DeferRequest(BaseModel):
    """Defer = postpone resolution. Curator can come back later."""
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=1000)


class DismissRequest(BaseModel):
    """Dismiss = false-positive. Note is REQUIRED — curator's justification."""
    model_config = ConfigDict(extra="forbid")

    note: str = Field(..., min_length=1, max_length=1000)
