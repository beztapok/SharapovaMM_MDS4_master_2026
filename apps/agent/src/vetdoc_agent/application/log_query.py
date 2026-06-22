"""Persistence for one query → response cycle (FR-7 logging).

Both `/api/agent/query` and `/api/agent/query/stream` call
`record_query_log` AFTER they finish the LangGraph run (success, refusal,
or LLM-side refusal). Schema lives in `infrastructure/db/models.py`.

Session handling:
  * No `session_id` → INSERT a fresh `agent_sessions` row, return its id.
  * `session_id` given → UPSERT (insert if missing, otherwise refresh
    `last_seen`). This lets the frontend persist a session UUID in
    `useState` across the chat (Sprint 4 already does), and the cron TTL
    job (Sprint 5.3) can prune stale sessions safely.

We deliberately do NOT raise on persistence failure — the SSE response is
already on the wire when this fires, and dropping a log row is preferable
to surfacing a 500 to the operator. The error is logged for debugging.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import insert, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc_agent.infrastructure.db.models import AgentQueryORM, AgentSessionORM

logger = logging.getLogger(__name__)


async def ensure_session(
    db: AsyncSession,
    session_id: uuid.UUID | None,
) -> uuid.UUID:
    """Return a valid `agent_sessions.id`, creating or refreshing as needed.

    If `session_id` is None → INSERT a new row, return generated UUID.
    If `session_id` is given → UPSERT (idempotent INSERT, then refresh
    `last_seen=NOW()`), so the client may hold an unknown UUID safely.
    """
    if session_id is None:
        stmt = (
            insert(AgentSessionORM)
            .returning(AgentSessionORM.id)
        )
        result = await db.execute(stmt)
        return result.scalar_one()

    # UPSERT: insert-or-do-nothing, then bump last_seen.
    insert_stmt = (
        pg_insert(AgentSessionORM)
        .values(id=session_id)
        .on_conflict_do_nothing(index_elements=[AgentSessionORM.id])
    )
    await db.execute(insert_stmt)

    update_stmt = (
        update(AgentSessionORM)
        .where(AgentSessionORM.id == session_id)
        .values(last_seen=text("NOW()"))
    )
    await db.execute(update_stmt)
    return session_id


async def record_query_log(
    db: AsyncSession,
    *,
    session_id: uuid.UUID | None,
    query_text: str,
    query_lang: str,
    output_lang: str,
    filter_hints: dict[str, Any] | None,
    retrieved: list[dict[str, Any]],
    response_text: str | None,
    citations: list[dict[str, Any]] | None,
    refused: bool,
    refusal_reason: str | None,
    llm_meta: dict[str, Any] | None,
    latency_ms: int,
) -> tuple[uuid.UUID, uuid.UUID]:
    """Ensure session + insert query row in one transaction.

    Returns `(session_id, query_id)`. Caller can echo `session_id` back to
    the client so the next request lands in the same conversation
    (Sprint 6 will use this for the LangGraph checkpointer thread_id).
    """
    resolved_session_id = await ensure_session(db, session_id)

    llm_in = llm_meta.get("input_tokens") if llm_meta else None
    llm_out = llm_meta.get("output_tokens") if llm_meta else None
    llm_cost = llm_meta.get("cost_usd") if llm_meta else None

    insert_stmt = (
        insert(AgentQueryORM)
        .values(
            session_id=resolved_session_id,
            query_text=query_text,
            query_lang=query_lang,
            output_lang=output_lang,
            filter_hints=filter_hints,
            retrieved=retrieved,
            response_text=response_text,
            citations=citations,
            refused=refused,
            refusal_reason=refusal_reason,
            llm_input_tokens=llm_in,
            llm_output_tokens=llm_out,
            llm_cost_usd=llm_cost,
            latency_ms=latency_ms,
        )
        .returning(AgentQueryORM.id)
    )
    result = await db.execute(insert_stmt)
    query_id = result.scalar_one()
    await db.commit()
    return resolved_session_id, query_id


async def safe_record(
    *,
    session_factory,
    **kwargs: Any,
) -> tuple[uuid.UUID, uuid.UUID] | None:
    """Wrapper that swallows persistence errors.

    Use from streaming endpoints where logging must not fail the response.
    """
    try:
        async with session_factory() as db:
            return await record_query_log(db, **kwargs)
    except Exception:
        logger.exception(
            "agent_queries persist failed (session=%s, refused=%s)",
            kwargs.get("session_id"),
            kwargs.get("refused"),
        )
        return None
