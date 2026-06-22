"""Phase 4 Sprint 5 — /api/agent/taxonomy-suggestions endpoint tests.

5 routes:
  GET    /api/agent/taxonomy-suggestions                — paginated list
  GET    /api/agent/taxonomy-suggestions/{id}           — full detail
  POST   /api/agent/taxonomy-suggestions/{id}/approve   — write aliases + invalidate cache
  POST   /api/agent/taxonomy-suggestions/{id}/reject    — note required
  POST   /api/agent/admin/mine-taxonomy-suggestions     — manual trigger

Tests use TestClient + dependency_overrides for the async session. The
mining endpoint patches the sync ``mine`` helper to avoid loading the
e5 encoder during unit tests.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from vetdoc_agent.infrastructure.db.session import get_session
from vetdoc_agent.main import app


# ── Fake suggestion row ─────────────────────────────────────────────────────


def _fake_suggestion(
    *,
    kind: str = "condition",
    status: str = "pending",
    members: list[dict] | None = None,
    suggested: str = "hip dysplasia",
    approved: str | None = None,
    source_doc_ids: list[str] | None = None,
):
    if members is None:
        members = [
            {"value": "hip dysplasia", "count": 8, "sample_chunk_ids": ["c1", "c2"]},
            {"value": "HD", "count": 2, "sample_chunk_ids": ["c3"]},
            {"value": "canine hip dysplasia", "count": 4, "sample_chunk_ids": ["c4"]},
        ]
    if source_doc_ids is None:
        source_doc_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    row = MagicMock()
    row.id = uuid.uuid4()
    row.kind = kind
    row.cluster_members = members
    row.suggested_canonical = suggested
    row.approved_canonical = approved
    row.status = status
    row.source_run_id = None
    row.source_doc_ids = source_doc_ids
    row.created_at = datetime(2026, 5, 24, 10, 0, tzinfo=timezone.utc)
    row.resolved_at = None
    row.resolved_by = None
    row.note = None
    return row


# ── Session override helpers ────────────────────────────────────────────────


def _install_list_override(rows: list, total: int):
    sess = MagicMock()
    sess.execute = AsyncMock()
    count_result = MagicMock()
    count_result.scalar_one = MagicMock(return_value=total)
    list_result = MagicMock()
    scalars = MagicMock()
    scalars.all = MagicMock(return_value=rows)
    list_result.scalars = MagicMock(return_value=scalars)
    sess.execute.side_effect = [count_result, list_result]

    async def _override():
        yield sess

    app.dependency_overrides[get_session] = _override
    return sess


def _install_get_one_override(row: Any):
    sess = MagicMock()
    sess.execute = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none = MagicMock(return_value=row)
    sess.execute.return_value = result

    async def _override():
        yield sess

    app.dependency_overrides[get_session] = _override
    return sess


def _install_approve_override(
    suggestion_row,
    aliased: int = 3,
    chunks_to_retag: int = 7,
):
    """Override for approve flow:
       1. GET suggestion by id  → scalar_one_or_none
       2. INSERT aliases (async_bulk_add_aliases internally)
       3. UPDATE suggestion → status='approved'
       4. SELECT count(*) on chunks  → scalar_one for chunks_to_retag
    """
    sess = MagicMock()
    sess.execute = AsyncMock()
    sess.commit = AsyncMock()

    # First call — GET suggestion.
    first = MagicMock()
    first.scalar_one_or_none = MagicMock(return_value=suggestion_row)
    # async_bulk_add_aliases internally calls execute on the insert stmt
    bulk_result = MagicMock()
    bulk_result.rowcount = aliased
    bulk_result.scalar_one_or_none = MagicMock(return_value=None)
    # UPDATE suggestion stmt
    update_result = MagicMock()
    update_result.rowcount = 1
    # chunks_to_retag count
    count_result = MagicMock()
    count_result.scalar_one = MagicMock(return_value=chunks_to_retag)

    sess.execute.side_effect = [first, bulk_result, update_result, count_result]

    async def _override():
        yield sess

    app.dependency_overrides[get_session] = _override
    return sess


def _install_reject_override(suggestion_row):
    sess = MagicMock()
    sess.execute = AsyncMock()
    sess.commit = AsyncMock()
    first = MagicMock()
    first.scalar_one_or_none = MagicMock(return_value=suggestion_row)
    update_result = MagicMock()
    update_result.rowcount = 1
    sess.execute.side_effect = [first, update_result]

    async def _override():
        yield sess

    app.dependency_overrides[get_session] = _override
    return sess


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


# ── GET list ────────────────────────────────────────────────────────────────


def test_list_default_filters_pending():
    rows = [_fake_suggestion(status="pending"), _fake_suggestion(status="pending")]
    _install_list_override(rows, total=2)
    client = TestClient(app)
    res = client.get("/api/agent/taxonomy-suggestions")
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    assert len(body["items"]) == 2
    item = body["items"][0]
    assert item["status"] == "pending"
    # Derived counts come through correctly.
    assert item["member_count"] == 3
    assert item["total_occurrences"] == 14  # 8+2+4
    assert item["source_doc_count"] == 2


def test_list_pagination_passes_through():
    _install_list_override([], total=100)
    client = TestClient(app)
    res = client.get(
        "/api/agent/taxonomy-suggestions?limit=10&offset=20&status=approved",
    )
    assert res.status_code == 200
    body = res.json()
    assert body["limit"] == 10
    assert body["offset"] == 20


def test_list_kind_filter_recognised():
    _install_list_override([], total=0)
    client = TestClient(app)
    res = client.get("/api/agent/taxonomy-suggestions?kind=drug")
    assert res.status_code == 200


def test_list_invalid_kind_rejected():
    _install_list_override([], total=0)
    client = TestClient(app)
    res = client.get("/api/agent/taxonomy-suggestions?kind=garbage")
    assert res.status_code == 422


# ── GET detail ──────────────────────────────────────────────────────────────


def test_detail_returns_full_payload():
    row = _fake_suggestion()
    _install_get_one_override(row)
    client = TestClient(app)
    res = client.get(f"/api/agent/taxonomy-suggestions/{row.id}")
    assert res.status_code == 200
    body = res.json()
    assert body["suggested_canonical"] == "hip dysplasia"
    assert {m["value"] for m in body["members"]} == {
        "hip dysplasia", "HD", "canine hip dysplasia",
    }
    assert len(body["source_doc_ids"]) == 2


def test_detail_404_when_missing():
    _install_get_one_override(None)
    client = TestClient(app)
    res = client.get(f"/api/agent/taxonomy-suggestions/{uuid.uuid4()}")
    assert res.status_code == 404


# ── POST approve ────────────────────────────────────────────────────────────


def test_approve_with_default_canonical_writes_aliases():
    row = _fake_suggestion()
    sess = _install_approve_override(row, aliased=3, chunks_to_retag=7)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/taxonomy-suggestions/{row.id}/approve",
        json={
            "canonical": "hip dysplasia",
            "members_to_alias": ["hip dysplasia", "HD", "canine hip dysplasia"],
            "note": "looks right",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["aliased"] == 3
    assert body["chunks_to_retag"] == 7
    assert body["suggestion"]["status"] == "approved"
    assert body["suggestion"]["approved_canonical"] == "hip dysplasia"
    assert sess.commit.await_count == 1


def test_approve_with_curator_override_canonical():
    """Curator can pick a canonical that's NOT the most-frequent member."""
    row = _fake_suggestion(suggested="hip dysplasia")
    _install_approve_override(row, aliased=2, chunks_to_retag=4)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/taxonomy-suggestions/{row.id}/approve",
        json={
            "canonical": "canine hip dysplasia",  # override
            "members_to_alias": ["hip dysplasia", "HD"],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["suggestion"]["approved_canonical"] == "canine hip dysplasia"


def test_approve_rejects_unknown_member():
    row = _fake_suggestion()
    _install_approve_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/taxonomy-suggestions/{row.id}/approve",
        json={
            "canonical": "hip dysplasia",
            "members_to_alias": ["hip dysplasia", "totally-unknown-value"],
        },
    )
    assert res.status_code == 400
    assert "not in cluster" in res.json()["detail"]


def test_approve_409_when_already_resolved():
    row = _fake_suggestion(status="approved")
    _install_approve_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/taxonomy-suggestions/{row.id}/approve",
        json={
            "canonical": "hip dysplasia",
            "members_to_alias": ["hip dysplasia"],
        },
    )
    assert res.status_code == 409


def test_approve_404_when_missing():
    _install_get_one_override(None)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/taxonomy-suggestions/{uuid.uuid4()}/approve",
        json={
            "canonical": "x",
            "members_to_alias": ["y"],
        },
    )
    assert res.status_code == 404


def test_approve_requires_members_to_alias_non_empty():
    """Pydantic enforces min_length=1 on members_to_alias."""
    row = _fake_suggestion()
    _install_approve_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/taxonomy-suggestions/{row.id}/approve",
        json={"canonical": "x", "members_to_alias": []},
    )
    assert res.status_code == 422


# ── POST reject ─────────────────────────────────────────────────────────────


def test_reject_requires_note():
    row = _fake_suggestion()
    _install_reject_override(row)
    client = TestClient(app)
    # Empty note → 422 from Pydantic min_length=1
    res = client.post(
        f"/api/agent/taxonomy-suggestions/{row.id}/reject",
        json={"note": ""},
    )
    assert res.status_code == 422


def test_reject_with_note_marks_rejected():
    row = _fake_suggestion()
    sess = _install_reject_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/taxonomy-suggestions/{row.id}/reject",
        json={"note": "false positive — these are different conditions"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "rejected"
    assert body["note"].startswith("false positive")
    assert sess.commit.await_count == 1


def test_reject_409_when_already_resolved():
    row = _fake_suggestion(status="rejected")
    _install_reject_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/taxonomy-suggestions/{row.id}/reject",
        json={"note": "x"},
    )
    assert res.status_code == 409


# ── POST admin/mine ─────────────────────────────────────────────────────────


def test_mine_endpoint_returns_report(monkeypatch):
    """Patch mine() + archive() so the test doesn't load e5 / hit DB."""
    from vetdoc_agent.api import taxonomy_suggestions as ts_module
    from vetdoc_agent.application.mine_taxonomy_suggestions import MineReport

    fake_engine = object()
    monkeypatch.setattr(ts_module, "_get_sync_engine", lambda: fake_engine)
    monkeypatch.setattr(
        ts_module,
        "archive_stale_suggestions",
        lambda engine, older_than_days=60: 0,
    )

    fake_report = MineReport(
        chunks_scanned=370,
        drug_values_total=180,
        drug_values_unknown=27,
        condition_values_total=420,
        condition_values_unknown=85,
        clusters_drug=1,
        clusters_condition=1,
        suggestions_inserted=2,
        suggestions_skipped_duplicate=0,
        duration_seconds=16.7,
    )
    monkeypatch.setattr(ts_module, "mine", lambda engine, **kwargs: fake_report)

    client = TestClient(app)
    res = client.post(
        "/api/agent/admin/mine-taxonomy-suggestions",
        json={},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["suggestions_inserted"] == 2
    assert body["clusters_analyzed"] == 2
    assert body["chunks_scanned"] == 370
    assert body["drug_values_unknown"] == 27
    assert body["condition_values_unknown"] == 85
