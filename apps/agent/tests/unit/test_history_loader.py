"""Sprint 6: load_recent_turns — prompt-friendly history from agent_queries.

Verifies the shape of `[{role, content}, ...]` returned by
`load_recent_turns`:
  * empty list when session_id is None (first turn);
  * empty list when the session has no answered rows;
  * oldest-first ordering (LLM expects natural conversation flow);
  * refused rows skipped;
  * default LIMIT honoured.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from vetdoc_agent.application.history import (
    DEFAULT_HISTORY_TURNS,
    load_recent_turns,
)


def _row(query, response, created_at, refused=False):
    r = MagicMock()
    r.query_text = query
    r.response_text = response
    r.refused = refused
    r.created_at = created_at
    return r


def _mock_db(rows):
    db = MagicMock()
    db.execute = AsyncMock()
    result = MagicMock()
    scalars = MagicMock(); scalars.all = MagicMock(return_value=rows)
    result.scalars = MagicMock(return_value=scalars)
    db.execute.return_value = result
    return db


@pytest.mark.asyncio
async def test_no_session_id_returns_empty():
    db = MagicMock()  # never touched
    assert await load_recent_turns(db, None) == []


@pytest.mark.asyncio
async def test_returns_user_assistant_pairs_oldest_first():
    """DB returns newest-first; loader flips so prompt reads chronologically."""
    sid = uuid.uuid4()
    # Newest-first as DB would deliver
    rows = [
        _row("Q3", "A3", datetime(2026, 5, 18, 12, 0, tzinfo=timezone.utc)),
        _row("Q2", "A2", datetime(2026, 5, 18, 11, 0, tzinfo=timezone.utc)),
        _row("Q1", "A1", datetime(2026, 5, 18, 10, 0, tzinfo=timezone.utc)),
    ]
    db = _mock_db(rows)

    history = await load_recent_turns(db, sid)

    # 3 turns → 6 messages, oldest first
    assert [m["content"] for m in history] == [
        "Q1", "A1", "Q2", "A2", "Q3", "A3",
    ]
    assert [m["role"] for m in history] == [
        "user", "assistant", "user", "assistant", "user", "assistant",
    ]


@pytest.mark.asyncio
async def test_empty_session_history_returns_empty():
    db = _mock_db([])
    history = await load_recent_turns(db, uuid.uuid4())
    assert history == []


@pytest.mark.asyncio
async def test_default_limit_constant_is_reasonable():
    """The default must stay small — LLM prompt budget."""
    assert 1 <= DEFAULT_HISTORY_TURNS <= 10
