"""Sprint 5: GET /api/agent/logs API surface.

Tests verify the request → response shape with a mocked AsyncSession.
Filters compile into SQLAlchemy where clauses; pagination math (limit /
offset / total) is asserted via the response body.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from vetdoc_agent.infrastructure.db.session import get_session
from vetdoc_agent.main import app


def _fake_row(*, refused=False, output_lang="uk", refusal_reason=None):
    row = MagicMock()
    row.id = uuid.uuid4()
    row.session_id = uuid.uuid4()
    row.created_at = datetime(2026, 5, 18, 10, 0, tzinfo=timezone.utc)
    row.query_text = "Доза для кота?"
    row.query_lang = "ru"
    row.output_lang = output_lang
    row.refused = refused
    row.refusal_reason = refusal_reason
    row.filter_hints = {"species": "cat", "drug_terms": ["amoxicillin"]}
    row.retrieved = [{"chunk_id": "a"}, {"chunk_id": "b"}]
    row.citations = [{"raw": "[X, p.12]"}]
    row.response_text = "…"
    row.llm_input_tokens = 100
    row.llm_output_tokens = 30
    row.llm_cost_usd = 0.001234
    row.latency_ms = 1234
    return row


def _install_db_override(rows: list, total: int):
    """Wire app.dependency_overrides so the endpoint sees our fake DB."""
    sess = MagicMock()
    sess.execute = AsyncMock()
    # First call (count) returns total; second (list) returns rows.
    count_result = MagicMock(); count_result.scalar_one = MagicMock(return_value=total)
    list_result = MagicMock()
    scalars = MagicMock(); scalars.all = MagicMock(return_value=rows)
    list_result.scalars = MagicMock(return_value=scalars)
    sess.execute.side_effect = [count_result, list_result]

    async def _override():
        yield sess

    app.dependency_overrides[get_session] = _override
    return sess


def _install_db_override_detail(row):
    sess = MagicMock()
    sess.execute = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none = MagicMock(return_value=row)
    sess.execute.return_value = result

    async def _override():
        yield sess

    app.dependency_overrides[get_session] = _override
    return sess


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


def test_list_logs_returns_compact_shape_and_pagination():
    rows = [_fake_row(refused=False), _fake_row(refused=True, refusal_reason="no_species")]
    _install_db_override(rows, total=42)

    client = TestClient(app)
    res = client.get("/api/agent/logs?limit=2&offset=0")
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 42
    assert body["limit"] == 2
    assert body["offset"] == 0
    assert len(body["items"]) == 2
    first = body["items"][0]
    assert first["retrieved_count"] == 2
    assert first["citation_count"] == 1
    assert first["species_hint"] == "cat"
    assert first["llm_cost_usd"] == pytest.approx(0.001234)


def test_list_logs_filter_refused_only_accepts_string_param():
    """FastAPI must accept refused=true/false as boolean query."""
    _install_db_override([_fake_row(refused=True)], total=1)
    client = TestClient(app)
    res = client.get("/api/agent/logs?refused=true")
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 1
    assert body["items"][0]["refused"] is True


def test_list_logs_rejects_invalid_limit():
    _install_db_override([], total=0)
    client = TestClient(app)
    assert client.get("/api/agent/logs?limit=0").status_code == 422
    assert client.get("/api/agent/logs?limit=999").status_code == 422


def test_get_log_returns_full_detail_or_404():
    row = _fake_row(refused=False)
    _install_db_override_detail(row)

    client = TestClient(app)
    res = client.get(f"/api/agent/logs/{row.id}")
    assert res.status_code == 200
    body = res.json()
    assert body["query_text"] == "Доза для кота?"
    assert body["retrieved"][0]["chunk_id"] == "a"
    assert body["citations"][0]["raw"] == "[X, p.12]"
    assert body["response_text"] == "…"

    # 404 path
    _install_db_override_detail(None)
    res404 = client.get(f"/api/agent/logs/{uuid.uuid4()}")
    assert res404.status_code == 404


def _install_db_override_scalars(rows):
    """Override where the endpoint calls .scalars().all() once (no count)."""
    sess = MagicMock()
    sess.execute = AsyncMock()
    result = MagicMock()
    scalars = MagicMock(); scalars.all = MagicMock(return_value=rows)
    result.scalars = MagicMock(return_value=scalars)
    sess.execute.return_value = result

    async def _override():
        yield sess

    app.dependency_overrides[get_session] = _override
    return sess


def test_get_session_conversation_returns_full_turns():
    """The chat UI reopens a logged conversation via this endpoint — it must
    return every turn with full detail (response_text + citations + retrieved),
    not the compact list shape."""
    sid = uuid.uuid4()
    rows = [_fake_row(refused=False), _fake_row(refused=True, refusal_reason="grounded")]
    for r in rows:
        r.session_id = sid
    _install_db_override_scalars(rows)

    client = TestClient(app)
    res = client.get(f"/api/agent/logs/session/{sid}")
    assert res.status_code == 200
    body = res.json()
    assert isinstance(body, list) and len(body) == 2
    # full detail present (not compact)
    assert body[0]["response_text"] == "…"
    assert body[0]["retrieved"][0]["chunk_id"] == "a"
    assert body[0]["citations"][0]["raw"] == "[X, p.12]"
    assert body[1]["refused"] is True
    assert body[1]["refusal_reason"] == "grounded"


def test_session_route_does_not_collide_with_log_id_route():
    """`/logs/session/{uuid}` must hit the conversation handler, not be parsed
    as `/logs/{log_id}` with log_id='session'."""
    _install_db_override_scalars([])
    client = TestClient(app)
    res = client.get(f"/api/agent/logs/session/{uuid.uuid4()}")
    assert res.status_code == 200
    assert res.json() == []
