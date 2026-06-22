"""Sprint 5: persistence helper for agent_queries (FR-7).

These tests verify that `record_query_log` and `ensure_session` issue
the right INSERTs / UPSERTs against the AsyncSession — we mock the
session so they stay fast and don't need a live Postgres.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from vetdoc_agent.application.log_query import (
    ensure_session,
    record_query_log,
    safe_record,
)


def _mock_session(scalar_value=None):
    """Build an AsyncSession-like mock that returns `scalar_value` from
    every execute().scalar_one() call."""
    sess = MagicMock()
    sess.execute = AsyncMock()
    sess.commit = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalar_one = MagicMock(return_value=scalar_value)
    sess.execute.return_value = result_mock
    return sess


@pytest.mark.asyncio
async def test_ensure_session_creates_new_when_none():
    """ensure_session(db, None) → INSERT, returns generated UUID."""
    new_id = uuid.uuid4()
    sess = _mock_session(scalar_value=new_id)

    result = await ensure_session(sess, None)

    assert result == new_id
    assert sess.execute.await_count == 1  # single INSERT for the new row


@pytest.mark.asyncio
async def test_ensure_session_upserts_when_id_given():
    """ensure_session(db, id) → idempotent INSERT + UPDATE last_seen."""
    existing_id = uuid.uuid4()
    sess = _mock_session()

    result = await ensure_session(sess, existing_id)

    assert result == existing_id
    # Two statements: INSERT … ON CONFLICT DO NOTHING + UPDATE last_seen
    assert sess.execute.await_count == 2


@pytest.mark.asyncio
async def test_record_query_log_persists_all_fields():
    """record_query_log inserts the full payload + commits."""
    session_uuid = uuid.uuid4()
    query_uuid = uuid.uuid4()

    sess = MagicMock()
    sess.execute = AsyncMock()
    sess.commit = AsyncMock()
    # First call (ensure_session INSERT) → session UUID.
    # Second call (agent_query INSERT) → query UUID.
    first = MagicMock(); first.scalar_one = MagicMock(return_value=session_uuid)
    second = MagicMock(); second.scalar_one = MagicMock(return_value=query_uuid)
    sess.execute.side_effect = [first, second]

    sid, qid = await record_query_log(
        sess,
        session_id=None,
        query_text="Доза амоксициліну для кота 4 кг?",
        query_lang="uk",
        output_lang="uk",
        filter_hints={"species": "cat", "drug_terms": ["amoxicillin"]},
        retrieved=[
            {"chunk_id": "a1", "page_start": 12, "document_id": "d1"},
        ],
        response_text="…",
        citations=[{"raw": "[X, p.12]", "matched_chunk_id": "a1"}],
        refused=False,
        refusal_reason=None,
        llm_meta={"input_tokens": 100, "output_tokens": 30, "cost_usd": 0.001},
        latency_ms=4321,
    )

    assert sid == session_uuid
    assert qid == query_uuid
    assert sess.execute.await_count == 2
    assert sess.commit.await_count == 1


@pytest.mark.asyncio
async def test_record_query_log_handles_refusal_without_llm_meta():
    """Refused-before-LLM paths must persist without crashing on missing meta."""
    session_uuid = uuid.uuid4()
    query_uuid = uuid.uuid4()

    sess = MagicMock()
    sess.execute = AsyncMock()
    sess.commit = AsyncMock()
    first = MagicMock(); first.scalar_one = MagicMock(return_value=session_uuid)
    second = MagicMock(); second.scalar_one = MagicMock(return_value=query_uuid)
    sess.execute.side_effect = [first, second]

    sid, qid = await record_query_log(
        sess,
        session_id=None,
        query_text="Какую дозу давать?",
        query_lang="ru",
        output_lang="uk",
        filter_hints=None,
        retrieved=[],
        response_text="Уточніть препарат…",
        citations=None,
        refused=True,
        refusal_reason="clarify",
        llm_meta=None,
        latency_ms=12,
    )

    assert sid == session_uuid
    assert qid == query_uuid


@pytest.mark.asyncio
async def test_safe_record_swallows_errors_and_returns_none():
    """safe_record must never raise — stream endpoint can't recover from one."""

    class _Boom:
        async def __aenter__(self):
            raise RuntimeError("db down")
        async def __aexit__(self, *a):
            return False

    def factory():
        return _Boom()

    result = await safe_record(
        session_factory=factory,
        session_id=None,
        query_text="x",
        query_lang="en",
        output_lang="en",
        filter_hints=None,
        retrieved=[],
        response_text=None,
        citations=None,
        refused=True,
        refusal_reason="no_data",
        llm_meta=None,
        latency_ms=1,
    )
    assert result is None
