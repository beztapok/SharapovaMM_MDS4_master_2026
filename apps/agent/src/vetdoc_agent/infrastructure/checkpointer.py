"""Sprint 6: LangGraph PostgresSaver wrapper.

The checkpointer needs a psycopg (NOT asyncpg) connection pool because
LangGraph's PostgresSaver issues raw SQL via psycopg. We keep the pool
separate from the SQLAlchemy asyncpg pool that owns agent_queries — same
DB, different driver protocols.

Lifespan-managed: `lifespan_checkpointer(app)` opens the pool on startup,
closes it on shutdown. The compiled graph holds a reference; API
endpoints pull the graph via `app.state.graph`.

Schema setup is owned by Alembic migration `0002_langgraph_checkpoints`
— we deliberately do NOT call `await saver.setup()` here because that
auto-creates tables outside Alembic's bookkeeping. The migration seeds
`checkpoint_migrations` so LangGraph sees its own setup as already
applied.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg_pool import AsyncConnectionPool

from vetdoc_agent.config import get_settings

logger = logging.getLogger(__name__)


def _psycopg_dsn() -> str:
    """Strip SQLAlchemy-style 'postgresql+driver://' prefix to a plain DSN."""
    settings = get_settings()
    raw = settings.database_url_sync
    # psycopg accepts 'postgresql://'; SQLAlchemy sync URL uses 'postgresql+psycopg://'
    prefix = "postgresql+psycopg://"
    if raw.startswith(prefix):
        return "postgresql://" + raw[len(prefix):]
    return raw


@asynccontextmanager
async def lifespan_checkpointer() -> AsyncIterator[AsyncPostgresSaver]:
    """Open the psycopg pool + LangGraph saver. Yield for app lifespan.

    Usage in FastAPI lifespan:

        async with lifespan_checkpointer() as saver:
            app.state.graph = build_graph().compile(checkpointer=saver)
            yield
    """
    dsn = _psycopg_dsn()
    pool = AsyncConnectionPool(
        conninfo=dsn,
        min_size=1,
        max_size=4,
        # autocommit MUST be True for PostgresSaver — it manages its own
        # transactions per statement, otherwise commits hang.
        kwargs={"autocommit": True, "prepare_threshold": 0},
        open=False,
    )
    await pool.open(wait=True)
    try:
        saver = AsyncPostgresSaver(pool)
        logger.info("PostgresSaver pool opened (min=1, max=4)")
        yield saver
    finally:
        await pool.close()
        logger.info("PostgresSaver pool closed")
