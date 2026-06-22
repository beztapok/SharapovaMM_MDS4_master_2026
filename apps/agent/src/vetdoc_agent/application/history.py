"""Sprint 6: conversation history loader for the LLM prompt.

The agent uses TWO state stores:

  * `agent_queries` (Sprint 5) — full audit trail for the curator,
    written via `record_query_log`.
  * `checkpoints` (Sprint 6, LangGraph PostgresSaver) — opaque blob per
    `thread_id` that lets `graph.ainvoke()` resume mid-graph state.

For FR-5 ("agent remembers previous turns") the **prompt** needs prior
`{user, assistant}` turns interpolated as context. The simplest source
of truth for that is `agent_queries`: it's denormalised, indexed,
covers BOTH the sync and the SSE-stream endpoints, and doesn't depend
on the checkpointer reading the same conversation.

`load_recent_turns(session_id, limit=5)` returns the last N answered
turns oldest→newest, ready to feed `build_system_prompt(..., history=)`.
Refusals are skipped — they're not useful context for the next turn
("I asked, you refused" isn't a fact).
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc_agent.infrastructure.db.models import AgentQueryORM

logger = logging.getLogger(__name__)

DEFAULT_HISTORY_TURNS = 5


async def load_recent_turns(
    db: AsyncSession,
    session_id: uuid.UUID | None,
    limit: int = DEFAULT_HISTORY_TURNS,
) -> list[dict]:
    """Return `[{role: user|assistant, content: str}]` oldest-first.

    No session_id → empty list (first turn of a fresh conversation).
    Refused rows skipped (no `response_text` to feed back).
    """
    if session_id is None:
        return []

    stmt = (
        select(AgentQueryORM)
        .where(
            AgentQueryORM.session_id == session_id,
            AgentQueryORM.refused.is_(False),
            AgentQueryORM.response_text.is_not(None),
        )
        .order_by(AgentQueryORM.created_at.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).scalars().all()

    # rows is newest-first; flip + flatten to {user, assistant} pairs.
    history: list[dict] = []
    for row in reversed(rows):
        history.append({"role": "user", "content": row.query_text})
        history.append({"role": "assistant", "content": row.response_text or ""})
    return history
