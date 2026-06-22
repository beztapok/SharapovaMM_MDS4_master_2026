"""Async SQLAlchemy session for the agent — same Postgres as Phase 1.

Same connection string (DATABASE_URL) so we can JOIN to Phase 1 tables
(chunks, chunk_metadata, documents) without a second connection pool.
PostgresSaver checkpointer (Sprint 6) uses the SYNC URL.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from vetdoc_agent.config import get_settings


@lru_cache(maxsize=1)
def get_engine():
    settings = get_settings()
    return create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
    )


@lru_cache(maxsize=1)
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency — opens a session per request."""
    async with get_sessionmaker()() as session:
        yield session
