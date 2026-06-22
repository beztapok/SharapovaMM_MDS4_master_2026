"""TTL cleanup for agent_sessions + cascade to agent_queries + checkpoints.

Per spec.md §6 Q6 + invariants.md operational constants table:
  Session TTL = 24h (configurable via AGENT_SESSION_TTL_HOURS).

Two cleanups in one transaction:

  1. DELETE FROM agent_sessions WHERE last_seen < NOW() - INTERVAL 'N hours'
     → ON DELETE CASCADE drops agent_queries via the FK from
       `0001_agent_queries.py`.

  2. (Sprint 6) Orphan-purge LangGraph checkpoint rows whose `thread_id`
     no longer references an agent_session. We CAN'T use a Postgres FK
     here because checkpoint tables are owned by LangGraph and use TEXT
     thread_id (UUID is stored as string). NOT EXISTS subquery on
     agent_sessions(id::text) does the same job once cleanup #1 has
     removed the parent.

Invocation:

  # one-shot
  docker compose exec agent-api python -m vetdoc_agent.jobs.cleanup_sessions

  # daily cron (host crontab)
  0 3 * * * docker compose -f /opt/vetdoc/docker-compose.yml exec -T \\
            agent-api python -m vetdoc_agent.jobs.cleanup_sessions

Prints a JSON line so it can be parsed by log shippers if needed.
Returns exit code 0 on success, 1 on DB error (cron picks up).
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys

from sqlalchemy import text

from vetdoc_agent.config import get_settings
from vetdoc_agent.infrastructure.db.session import get_sessionmaker

logger = logging.getLogger(__name__)


async def cleanup_sessions(ttl_hours: int | None = None) -> dict:
    """Delete stale agent_sessions + orphaned LangGraph checkpoints."""
    settings = get_settings()
    hours = ttl_hours if ttl_hours is not None else settings.agent_session_ttl_hours

    sessionmaker = get_sessionmaker()
    async with sessionmaker() as db:
        # ── 1. agent_sessions TTL ────────────────────────────────────────
        count_stmt = text(
            "SELECT COUNT(*) FROM agent_sessions "
            "WHERE last_seen < NOW() - make_interval(hours => :h)"
        )
        sessions_count = (await db.execute(count_stmt, {"h": hours})).scalar_one()

        delete_stmt = text(
            "DELETE FROM agent_sessions "
            "WHERE last_seen < NOW() - make_interval(hours => :h)"
        )
        await db.execute(delete_stmt, {"h": hours})

        # ── 2. LangGraph checkpoint orphans (Sprint 6) ───────────────────
        # No FK on checkpoint_* tables (owned by langgraph-checkpoint-postgres).
        # Cast id::text to match TEXT thread_id; this also covers rows
        # whose session got deleted by step 1 above.
        orphan_count = (await db.execute(text(
            "SELECT COUNT(DISTINCT thread_id) FROM checkpoints "
            "WHERE NOT EXISTS ("
            "  SELECT 1 FROM agent_sessions s WHERE s.id::text = checkpoints.thread_id"
            ")"
        ))).scalar_one()
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            await db.execute(text(
                f"DELETE FROM {table} "
                f"WHERE NOT EXISTS ("
                f"  SELECT 1 FROM agent_sessions s WHERE s.id::text = {table}.thread_id"
                f")"
            ))

        await db.commit()

    return {
        "deleted_sessions": int(sessions_count),
        "deleted_checkpoint_threads": int(orphan_count),
        "ttl_hours": hours,
        "ok": True,
    }


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        result = asyncio.run(cleanup_sessions())
    except Exception as exc:
        logger.exception("cleanup_sessions failed")
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
