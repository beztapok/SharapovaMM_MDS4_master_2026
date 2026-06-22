"""Phase 4 Sprint 5 — /api/agent/taxonomy-suggestions endpoints.

5 routes:
  GET    /api/agent/taxonomy-suggestions                — paginated list
  GET    /api/agent/taxonomy-suggestions/{id}           — full detail
  POST   /api/agent/taxonomy-suggestions/{id}/approve   — write aliases + invalidate cache
  POST   /api/agent/taxonomy-suggestions/{id}/reject    — mark rejected (note required)
  POST   /api/agent/admin/mine-taxonomy-suggestions     — manual mine trigger

Approve flow:
  1. Validate cluster is still pending (4xx if already resolved).
  2. INSERT N rows into taxonomy_aliases_dynamic (one per
     ``members_to_alias`` entry, canonical = ``payload.canonical``).
  3. UPDATE the suggestion row → status='approved', approved_canonical,
     note, resolved_at, resolved_by='localhost'.
  4. Commit transaction.
  5. Invalidate the overlay cache so the next normalize_*_dyn() picks up
     the change without waiting for the 60s TTL.
  6. Surface chunks_to_retag count — the UI shows a banner pointing the
     curator at `make auto-tag-relations document=<id>` + `make
     graph-rebuild` (deferred until they're ready).

Localhost-only single user (INV-7); resolved_by='localhost' is a constant.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, text as sql_text, update
from sqlalchemy.engine import Engine, create_engine
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc.infrastructure.db.models import (
    ChunkORM,
    TaxonomySuggestionORM,
)
from vetdoc_agent.application.mine_taxonomy_suggestions import (
    MineReport,
    archive_stale_suggestions,
    mine,
)
from vetdoc_agent.config import get_settings
from vetdoc_agent.infrastructure.db.session import get_session
from vetdoc_agent.infrastructure.taxonomy_alias_repo import (
    async_bulk_add_aliases,
    invalidate_cache,
)
from vetdoc_agent.schemas.taxonomy import (
    ApproveRequest,
    ApproveResponse,
    Kind,
    MineRequest,
    MineResponse,
    RejectRequest,
    SuggestionStatus,
    TaxonomySuggestionDetail,
    TaxonomySuggestionListItem,
    TaxonomySuggestionListResponse,
    TaxonomySuggestionMember,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["taxonomy-suggestions"])

_RESOLVED_BY = "localhost"  # INV-7

StatusFilter = Literal[
    "pending", "approved", "rejected", "archived", "all",
]
KindFilter = Literal["drug", "condition", "all"]


# ── Sync engine helper (mine() needs sync access) ──────────────────────────


def _get_sync_engine() -> Engine:
    """Lazy sync engine for the mine() entry point.

    The async stack is fine for endpoint queries, but mine() uses sync
    SQLAlchemy because it shares the build_graph / auto_tag_relations
    sync helpers. One engine per process; we don't dispose between
    requests (mining is rare).
    """
    settings = get_settings()
    dsn = settings.database_url_sync or settings.database_url.replace(
        "+asyncpg", "+psycopg",
    )
    return create_engine(dsn, future=True, pool_pre_ping=True)


# ── Row → DTO mappers ──────────────────────────────────────────────────────


def _row_to_list_item(row: TaxonomySuggestionORM) -> TaxonomySuggestionListItem:
    members = list(row.cluster_members or [])
    total = sum(int(m.get("count", 0)) for m in members)
    source_docs = list(row.source_doc_ids or [])
    return TaxonomySuggestionListItem(
        id=row.id,
        kind=row.kind,  # type: ignore[arg-type]
        suggested_canonical=row.suggested_canonical,
        approved_canonical=row.approved_canonical,
        status=row.status,  # type: ignore[arg-type]
        member_count=len(members),
        total_occurrences=total,
        source_doc_count=len(source_docs),
        source_run_id=row.source_run_id,
        created_at=row.created_at,
    )


def _row_to_detail(row: TaxonomySuggestionORM) -> TaxonomySuggestionDetail:
    members = [
        TaxonomySuggestionMember(
            value=m.get("value", ""),
            count=int(m.get("count", 0)),
            sample_chunk_ids=list(m.get("sample_chunk_ids") or []),
        )
        for m in (row.cluster_members or [])
    ]
    return TaxonomySuggestionDetail(
        id=row.id,
        kind=row.kind,  # type: ignore[arg-type]
        suggested_canonical=row.suggested_canonical,
        approved_canonical=row.approved_canonical,
        status=row.status,  # type: ignore[arg-type]
        members=members,
        source_doc_ids=[UUID(s) for s in (row.source_doc_ids or [])],
        source_run_id=row.source_run_id,
        created_at=row.created_at,
        resolved_at=row.resolved_at,
        resolved_by=row.resolved_by,
        note=row.note,
    )


# ── GET list ────────────────────────────────────────────────────────────────


@router.get(
    "/taxonomy-suggestions", response_model=TaxonomySuggestionListResponse,
)
async def list_suggestions(
    db: AsyncSession = Depends(get_session),
    status_filter: StatusFilter = Query(default="pending", alias="status"),
    kind: KindFilter = Query(default="all"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> TaxonomySuggestionListResponse:
    """Filterable list of suggestions, newest first.

    Default ``status='pending'`` — the queue badge in AppShell polls this.
    """
    base = select(TaxonomySuggestionORM)
    if status_filter != "all":
        base = base.where(TaxonomySuggestionORM.status == status_filter)
    if kind != "all":
        base = base.where(TaxonomySuggestionORM.kind == kind)

    count_stmt = select(func.count()).select_from(base.subquery())
    total = (await db.execute(count_stmt)).scalar_one()

    list_stmt = (
        base.order_by(TaxonomySuggestionORM.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await db.execute(list_stmt)).scalars().all()
    items = [_row_to_list_item(r) for r in rows]
    return TaxonomySuggestionListResponse(
        items=items, total=total, limit=limit, offset=offset,
    )


# ── GET detail ──────────────────────────────────────────────────────────────


@router.get(
    "/taxonomy-suggestions/{suggestion_id}",
    response_model=TaxonomySuggestionDetail,
)
async def get_suggestion(
    suggestion_id: UUID,
    db: AsyncSession = Depends(get_session),
) -> TaxonomySuggestionDetail:
    stmt = select(TaxonomySuggestionORM).where(
        TaxonomySuggestionORM.id == suggestion_id,
    )
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    return _row_to_detail(row)


# ── POST approve ────────────────────────────────────────────────────────────


@router.post(
    "/taxonomy-suggestions/{suggestion_id}/approve",
    response_model=ApproveResponse,
)
async def approve_suggestion(
    suggestion_id: UUID,
    payload: ApproveRequest,
    db: AsyncSession = Depends(get_session),
) -> ApproveResponse:
    """Write N aliases + mark suggestion approved + invalidate overlay cache.

    The retag + graph-rebuild steps are NOT triggered server-side here —
    that's intentionally curator-driven from the UI (banner with the
    make targets). Approving the aliases alone is enough for FUTURE
    queries to normalize; existing graph nodes consolidate on the next
    rebuild.
    """
    row = (
        await db.execute(
            select(TaxonomySuggestionORM).where(
                TaxonomySuggestionORM.id == suggestion_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    if row.status != "pending":
        raise HTTPException(
            status_code=409,
            detail=f"Suggestion already resolved: {row.status}",
        )

    # Validate that every member_to_alias is actually in the cluster.
    member_values = {
        m.get("value", "").lower() for m in (row.cluster_members or [])
    }
    requested = [m.lower().strip() for m in payload.members_to_alias]
    unknown = [m for m in requested if m not in member_values]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=(
                f"members_to_alias contains values not in cluster: {unknown}"
            ),
        )

    items = [(raw, payload.canonical) for raw in requested]
    aliased = await async_bulk_add_aliases(
        db,
        kind=row.kind,  # type: ignore[arg-type]
        items=items,
        created_by_suggestion_id=row.id,
    )

    now = datetime.now(timezone.utc)
    await db.execute(
        update(TaxonomySuggestionORM)
        .where(TaxonomySuggestionORM.id == suggestion_id)
        .values(
            status="approved",
            approved_canonical=payload.canonical,
            resolved_at=now,
            resolved_by=_RESOLVED_BY,
            note=payload.note,
        )
    )
    await db.commit()

    # Drop the overlay cache for this kind so future normalize_*_dyn()
    # picks up the new aliases without waiting for the 60s TTL.
    invalidate_cache(row.kind)  # type: ignore[arg-type]

    # Count chunks that would be re-tagged (heads-up for the UI; the
    # actual retag is curator-triggered via `make auto-tag-relations`).
    chunks_to_retag = 0
    if row.source_doc_ids:
        chunks_to_retag = (
            await db.execute(
                select(func.count())
                .select_from(ChunkORM)
                .where(ChunkORM.document_id.in_(
                    [UUID(d) for d in row.source_doc_ids],
                ))
                .where(ChunkORM.validation_status == "approved")
            )
        ).scalar_one()

    # Mutate in-memory row to match committed state.
    row.status = "approved"
    row.approved_canonical = payload.canonical
    row.resolved_at = now
    row.resolved_by = _RESOLVED_BY
    row.note = payload.note

    return ApproveResponse(
        suggestion=_row_to_detail(row),
        aliased=aliased,
        chunks_to_retag=int(chunks_to_retag),
    )


# ── POST reject ─────────────────────────────────────────────────────────────


@router.post(
    "/taxonomy-suggestions/{suggestion_id}/reject",
    response_model=TaxonomySuggestionDetail,
)
async def reject_suggestion(
    suggestion_id: UUID,
    payload: RejectRequest,
    db: AsyncSession = Depends(get_session),
) -> TaxonomySuggestionDetail:
    """Mark suggestion as rejected. Note is REQUIRED (Pydantic enforces)."""
    row = (
        await db.execute(
            select(TaxonomySuggestionORM).where(
                TaxonomySuggestionORM.id == suggestion_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    if row.status != "pending":
        raise HTTPException(
            status_code=409,
            detail=f"Suggestion already resolved: {row.status}",
        )

    now = datetime.now(timezone.utc)
    await db.execute(
        update(TaxonomySuggestionORM)
        .where(TaxonomySuggestionORM.id == suggestion_id)
        .values(
            status="rejected",
            resolved_at=now,
            resolved_by=_RESOLVED_BY,
            note=payload.note,
        )
    )
    await db.commit()

    row.status = "rejected"
    row.resolved_at = now
    row.resolved_by = _RESOLVED_BY
    row.note = payload.note
    return _row_to_detail(row)


# ── POST admin/mine ─────────────────────────────────────────────────────────


@router.post(
    "/admin/mine-taxonomy-suggestions",
    response_model=MineResponse,
)
async def admin_mine_taxonomy_suggestions(
    payload: MineRequest | None = None,
) -> MineResponse:
    """Trigger the mining job synchronously.

    The job uses a sync engine (same as build_graph / auto_tag_relations)
    because the chunk_metadata scan + clustering already share sync DB
    plumbing. Wrapped in ``asyncio.to_thread`` so the event loop isn't
    blocked while the e5 encoder embeds new candidates.
    """
    import asyncio

    payload = payload or MineRequest()

    engine = _get_sync_engine()
    # Sweep stale rows BEFORE mining so we don't accidentally collide
    # signatures with a 60-day-old archived row (mine() already excludes
    # non-pending rows from dedup, but archive sweep keeps the queue tidy).
    await asyncio.to_thread(archive_stale_suggestions, engine, older_than_days=60)

    report: MineReport = await asyncio.to_thread(
        mine,
        engine,
        document_ids=payload.document_ids,
        source_run_id=payload.since_run_id,
    )
    return MineResponse(
        suggestions_inserted=report.suggestions_inserted,
        suggestions_skipped_duplicate=report.suggestions_skipped_duplicate,
        clusters_analyzed=report.clusters_drug + report.clusters_condition,
        chunks_scanned=report.chunks_scanned,
        drug_values_unknown=report.drug_values_unknown,
        condition_values_unknown=report.condition_values_unknown,
        duration_seconds=report.duration_seconds,
    )
