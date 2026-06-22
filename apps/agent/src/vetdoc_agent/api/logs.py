"""Sprint 5: /api/agent/logs — curator view of agent_queries.

GET /api/agent/logs
  query params:
    refused: bool | None    — filter (true | false | unset)
    output_lang: "uk" | "en" | None
    session_id: UUID | None
    q: str | None           — ILIKE substring of query_text
    limit: int = 50         — page size (≤ 200)
    offset: int = 0
  → {items, total, limit, offset}

GET /api/agent/logs/{id}
  → LogsDetail (full retrieved + citations + LLM meta)

No auth — Phase 2 stays single-user localhost per spec.md §6 Q8.
Heavy fields (retrieved JSONB / citations JSONB / response_text) are
excluded from the list view to keep payloads small.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc_agent.infrastructure.db.models import AgentQueryORM
from vetdoc_agent.infrastructure.db.session import get_session
from vetdoc_agent.schemas.logs import LogsDetail, LogsList, LogsListItem

logger = logging.getLogger(__name__)
router = APIRouter(tags=["logs"])

OutputLangParam = Literal["uk", "en"]


def _row_to_item(row: AgentQueryORM) -> LogsListItem:
    hints = row.filter_hints or {}
    retrieved = row.retrieved or []
    citations = row.citations or []
    cost = float(row.llm_cost_usd) if row.llm_cost_usd is not None else None
    return LogsListItem(
        id=row.id,
        session_id=row.session_id,
        created_at=row.created_at,
        query_text=row.query_text,
        query_lang=row.query_lang,
        output_lang=row.output_lang,  # type: ignore[arg-type]
        refused=row.refused,
        refusal_reason=row.refusal_reason,  # type: ignore[arg-type]
        species_hint=(hints.get("species") if isinstance(hints, dict) else None),
        retrieved_count=len(retrieved) if isinstance(retrieved, list) else 0,
        citation_count=len(citations) if isinstance(citations, list) else 0,
        latency_ms=row.latency_ms,
        llm_input_tokens=row.llm_input_tokens,
        llm_output_tokens=row.llm_output_tokens,
        llm_cost_usd=cost,
    )


@router.get("/logs", response_model=LogsList)
async def list_logs(
    db: AsyncSession = Depends(get_session),
    refused: bool | None = Query(default=None),
    output_lang: OutputLangParam | None = Query(default=None),
    session_id: UUID | None = Query(default=None),
    q: str | None = Query(default=None, max_length=500),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> LogsList:
    """List query logs with optional filters, newest-first."""
    base = select(AgentQueryORM)
    if refused is not None:
        base = base.where(AgentQueryORM.refused.is_(refused))
    if output_lang is not None:
        base = base.where(AgentQueryORM.output_lang == output_lang)
    if session_id is not None:
        base = base.where(AgentQueryORM.session_id == session_id)
    if q:
        base = base.where(AgentQueryORM.query_text.ilike(f"%{q}%"))
    if date_from is not None:
        base = base.where(AgentQueryORM.created_at >= date_from)
    if date_to is not None:
        base = base.where(AgentQueryORM.created_at <= date_to)

    total_stmt = select(func.count()).select_from(base.subquery())
    total = (await db.execute(total_stmt)).scalar_one()

    list_stmt = (
        base.order_by(AgentQueryORM.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await db.execute(list_stmt)).scalars().all()

    return LogsList(
        items=[_row_to_item(r) for r in rows],
        total=int(total),
        limit=limit,
        offset=offset,
    )


def _row_to_detail(row: AgentQueryORM) -> LogsDetail:
    cost = float(row.llm_cost_usd) if row.llm_cost_usd is not None else None
    return LogsDetail(
        id=row.id,
        session_id=row.session_id,
        created_at=row.created_at,
        query_text=row.query_text,
        query_lang=row.query_lang,
        output_lang=row.output_lang,  # type: ignore[arg-type]
        filter_hints=row.filter_hints,
        retrieved=row.retrieved or [],
        response_text=row.response_text,
        citations=row.citations,
        refused=row.refused,
        refusal_reason=row.refusal_reason,  # type: ignore[arg-type]
        llm_input_tokens=row.llm_input_tokens,
        llm_output_tokens=row.llm_output_tokens,
        llm_cost_usd=cost,
        latency_ms=row.latency_ms,
    )


# NOTE: must be registered BEFORE `/logs/{log_id}` — otherwise "session"
# would be parsed as a UUID log_id and 422.
@router.get("/logs/session/{session_id}", response_model=list[LogsDetail])
async def get_session_conversation(
    session_id: UUID,
    db: AsyncSession = Depends(get_session),
) -> list[LogsDetail]:
    """Full conversation for one session — every turn (query + response +
    citations + retrieved) in chronological order. Used by the chat UI to
    reopen a logged conversation in the chat window exactly as the operator
    saw it, and to restore the in-progress conversation after a refresh."""
    stmt = (
        select(AgentQueryORM)
        .where(AgentQueryORM.session_id == session_id)
        .order_by(AgentQueryORM.created_at.asc())
    )
    rows = (await db.execute(stmt)).scalars().all()
    return [_row_to_detail(r) for r in rows]


@router.get("/logs/{log_id}", response_model=LogsDetail)
async def get_log(
    log_id: UUID,
    db: AsyncSession = Depends(get_session),
) -> LogsDetail:
    """Full trace for one query log — retrieved chunks + citations + LLM meta."""
    stmt = select(AgentQueryORM).where(AgentQueryORM.id == log_id)
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="log not found")
    return _row_to_detail(row)
