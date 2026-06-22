"""Phase 4 Sprint 3 — /api/agent/conflicts endpoints (5 endpoints).

GET    /api/agent/conflicts                  — paginated list
GET    /api/agent/conflicts/{id}             — full detail
POST   /api/agent/conflicts/{id}/resolve     — bilateral resolution
POST   /api/agent/conflicts/{id}/defer       — postpone
POST   /api/agent/conflicts/{id}/dismiss     — mark false positive

Resolve flow transactional shape:
  1. Load conflict by id (validate status pending/auto_resolved).
  2. For each side with action='archive':
       UPDATE chunks SET deprecated_at=NOW(),
                         superseded_by_chunk_id=<other_chunk_id>
       WHERE id=<this_side_chunk_id>
  3. UPDATE conflict_reviews SET status='resolved',
                                  resolution=<dict>,
                                  resolved_at=NOW(),
                                  resolved_by='localhost',
                                  note=<optional>
       WHERE id=<conflict_id>
  4. Commit Postgres transaction.
  5. Best-effort Chroma payload sync for archived chunks. If sync fails,
     log a warning — Postgres is authoritative; the bulk reconciler
     script catches drift.

Localhost-only single user (INV-7); resolved_by='localhost' is a constant.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-6, §FR-7.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 3.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc.infrastructure.db.models import ConflictReviewORM
from vetdoc_agent.config import get_settings
from vetdoc_agent.infrastructure.chroma_sync import (
    sync_deprecated_chunks_to_chroma,
)
from vetdoc_agent.infrastructure.db.session import get_session
from vetdoc_agent.schemas.conflict import (
    ConflictDetail,
    ConflictListItem,
    ConflictListResponse,
    ConflictSideSnapshot,
    ConflictStatus,
    ConflictType,
    DeferRequest,
    DismissRequest,
    ResolveRequest,
    SeverityTier,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["conflicts"])


_RESOLVED_BY = "localhost"  # INV-7; single-user mode

StatusFilter = Literal[
    "pending", "resolved", "auto_resolved", "dismissed", "deferred", "all",
]
SeverityFilter = Literal["HITL_REQUIRED", "AUTO_RESOLVED", "all"]


# ── Open Chroma collection lazily (so tests can monkey-patch) ───────────────


def _open_chroma_collection():  # pragma: no cover - thin shim
    from vetdoc.infrastructure.chromadb_client import get_collection

    settings = get_settings()
    return get_collection(name=settings.chroma_collection)


# ── Row → DTO mappers ───────────────────────────────────────────────────────


def _row_to_list_item(row: ConflictReviewORM) -> ConflictListItem:
    return ConflictListItem(
        id=row.id,
        type=row.type,  # type: ignore[arg-type]
        severity=row.severity,  # type: ignore[arg-type]
        entity_label=row.entity_label,
        entity_key=row.entity_key,
        relation_type=row.relation_type,
        target_label=row.target_label,
        target_key=row.target_key,
        existing_doc_id=row.existing_doc_id,
        incoming_doc_id=row.incoming_doc_id,
        status=row.status,  # type: ignore[arg-type]
        created_at=row.created_at,
    )


def _row_to_detail(row: ConflictReviewORM) -> ConflictDetail:
    return ConflictDetail(
        id=row.id,
        type=row.type,  # type: ignore[arg-type]
        severity=row.severity,  # type: ignore[arg-type]
        entity_label=row.entity_label,
        entity_key=row.entity_key,
        relation_type=row.relation_type,
        target_label=row.target_label,
        target_key=row.target_key,
        existing_doc_id=row.existing_doc_id,
        incoming_doc_id=row.incoming_doc_id,
        status=row.status,  # type: ignore[arg-type]
        created_at=row.created_at,
        existing=ConflictSideSnapshot(
            doc_id=row.existing_doc_id,
            chunk_id=row.existing_chunk_id,
            props=dict(row.existing_props or {}),
        ),
        incoming=ConflictSideSnapshot(
            doc_id=row.incoming_doc_id,
            chunk_id=row.incoming_chunk_id,
            props=dict(row.incoming_props or {}),
        ),
        resolution=row.resolution,
        resolved_by=row.resolved_by,
        resolved_at=row.resolved_at,
        note=row.note,
    )


# ── GET list ────────────────────────────────────────────────────────────────


@router.get("/conflicts", response_model=ConflictListResponse)
async def list_conflicts(
    db: AsyncSession = Depends(get_session),
    status_filter: StatusFilter = Query(default="pending", alias="status"),
    severity: SeverityFilter = Query(default="all"),
    doc_id: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> ConflictListResponse:
    """Filterable list of conflicts, newest first. Default filters to
    ``status='pending'`` because that's the only thing the UI badges."""
    base = select(ConflictReviewORM)
    if status_filter != "all":
        base = base.where(ConflictReviewORM.status == status_filter)
    if severity != "all":
        base = base.where(ConflictReviewORM.severity == severity)
    if doc_id is not None:
        base = base.where(
            (ConflictReviewORM.existing_doc_id == doc_id)
            | (ConflictReviewORM.incoming_doc_id == doc_id)
        )

    count_stmt = select(func.count()).select_from(base.subquery())
    total = (await db.execute(count_stmt)).scalar_one()

    list_stmt = (
        base.order_by(ConflictReviewORM.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await db.execute(list_stmt)).scalars().all()
    items = [_row_to_list_item(r) for r in rows]
    return ConflictListResponse(items=items, total=total, limit=limit, offset=offset)


# ── GET detail ──────────────────────────────────────────────────────────────


@router.get("/conflicts/{conflict_id}", response_model=ConflictDetail)
async def get_conflict(
    conflict_id: UUID,
    db: AsyncSession = Depends(get_session),
) -> ConflictDetail:
    stmt = select(ConflictReviewORM).where(ConflictReviewORM.id == conflict_id)
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Conflict not found")
    return _row_to_detail(row)


# ── POST resolve ────────────────────────────────────────────────────────────


@router.post("/conflicts/{conflict_id}/resolve", response_model=ConflictDetail)
async def resolve_conflict(
    conflict_id: UUID,
    payload: ResolveRequest,
    db: AsyncSession = Depends(get_session),
) -> ConflictDetail:
    """Bilateral resolution. See module docstring for transaction shape."""
    row = (
        await db.execute(
            select(ConflictReviewORM).where(ConflictReviewORM.id == conflict_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Conflict not found")

    if row.status in ("resolved", "dismissed"):
        raise HTTPException(
            status_code=409,
            detail=f"Conflict already in terminal status: {row.status}",
        )

    now = datetime.now(timezone.utc)
    chunks_to_archive: list[UUID] = []

    # Per-side archive logic — write chunks.deprecated_at + superseded link.
    if payload.existing_action == "archive":
        await _archive_chunk(
            db, row.existing_chunk_id, superseded_by=row.incoming_chunk_id, now=now,
        )
        chunks_to_archive.append(row.existing_chunk_id)
    if payload.incoming_action == "archive":
        await _archive_chunk(
            db, row.incoming_chunk_id, superseded_by=row.existing_chunk_id, now=now,
        )
        chunks_to_archive.append(row.incoming_chunk_id)

    resolution = {
        "existing_action": payload.existing_action,
        "incoming_action": payload.incoming_action,
    }
    await db.execute(
        update(ConflictReviewORM)
        .where(ConflictReviewORM.id == conflict_id)
        .values(
            status="resolved",
            resolution=resolution,
            resolved_by=_RESOLVED_BY,
            resolved_at=now,
            note=payload.note,
        )
    )
    await db.commit()

    # Best-effort Chroma sync for archived chunks. Postgres is authoritative
    # — drift is fixable by scripts/curate_chroma_payload_sync.py.
    if chunks_to_archive:
        await _best_effort_chroma_sync(chunks_to_archive, deprecated_at=now)

    # Mutate in-memory row to match committed state (saves a SELECT round-trip).
    row.status = "resolved"
    row.resolution = resolution
    row.resolved_by = _RESOLVED_BY
    row.resolved_at = now
    row.note = payload.note
    return _row_to_detail(row)


# ── POST defer ──────────────────────────────────────────────────────────────


@router.post("/conflicts/{conflict_id}/defer", response_model=ConflictDetail)
async def defer_conflict(
    conflict_id: UUID,
    payload: DeferRequest,
    db: AsyncSession = Depends(get_session),
) -> ConflictDetail:
    """Mark as deferred — curator will come back later. No chunk update."""
    row = (
        await db.execute(
            select(ConflictReviewORM).where(ConflictReviewORM.id == conflict_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Conflict not found")
    if row.status in ("resolved", "dismissed"):
        raise HTTPException(
            status_code=409,
            detail=f"Conflict already in terminal status: {row.status}",
        )

    await db.execute(
        update(ConflictReviewORM)
        .where(ConflictReviewORM.id == conflict_id)
        .values(status="deferred", note=payload.note)
    )
    await db.commit()
    row.status = "deferred"
    row.note = payload.note
    return _row_to_detail(row)


# ── POST dismiss ────────────────────────────────────────────────────────────


@router.post("/conflicts/{conflict_id}/dismiss", response_model=ConflictDetail)
async def dismiss_conflict(
    conflict_id: UUID,
    payload: DismissRequest,
    db: AsyncSession = Depends(get_session),
) -> ConflictDetail:
    """Mark as false-positive. Note is REQUIRED (Pydantic enforces)."""
    row = (
        await db.execute(
            select(ConflictReviewORM).where(ConflictReviewORM.id == conflict_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Conflict not found")
    if row.status in ("resolved", "dismissed"):
        raise HTTPException(
            status_code=409,
            detail=f"Conflict already in terminal status: {row.status}",
        )

    now = datetime.now(timezone.utc)
    await db.execute(
        update(ConflictReviewORM)
        .where(ConflictReviewORM.id == conflict_id)
        .values(
            status="dismissed",
            resolved_by=_RESOLVED_BY,
            resolved_at=now,
            note=payload.note,
        )
    )
    await db.commit()
    row.status = "dismissed"
    row.resolved_by = _RESOLVED_BY
    row.resolved_at = now
    row.note = payload.note
    return _row_to_detail(row)


# ── Internal helpers ────────────────────────────────────────────────────────


async def _archive_chunk(
    db: AsyncSession,
    chunk_id: UUID,
    *,
    superseded_by: UUID,
    now: datetime,
) -> None:
    """Write deprecated_at + superseded_by_chunk_id on a chunk row."""
    from vetdoc.infrastructure.db.models import ChunkORM

    await db.execute(
        update(ChunkORM)
        .where(ChunkORM.id == chunk_id)
        .values(deprecated_at=now, superseded_by_chunk_id=superseded_by)
    )


async def _best_effort_chroma_sync(
    chunk_ids: list[UUID], *, deprecated_at: datetime,
) -> None:
    """Update Chroma payload off the request thread. Failures are logged
    but don't roll back the Postgres transaction — the bulk reconciler
    script catches drift."""
    try:
        collection = _open_chroma_collection()
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not open Chroma collection for sync: %s", e)
        return
    str_ids = [str(c) for c in chunk_ids]
    try:
        # sync_deprecated_chunks_to_chroma is a sync helper; run in a thread
        # so we don't block the event loop on Chroma HTTP I/O.
        await asyncio.to_thread(
            sync_deprecated_chunks_to_chroma,
            collection, str_ids, deprecated_at=deprecated_at,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "Chroma sync failed for chunks %s — will reconcile via script: %s",
            str_ids, e,
        )
