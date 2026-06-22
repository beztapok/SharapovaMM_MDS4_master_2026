"""Phase 4 Sprint 3 — /api/agent/conflicts endpoint tests.

Verifies 5 endpoints:
  * GET    /api/agent/conflicts                       — paginated list
  * GET    /api/agent/conflicts/{id}                  — full detail
  * POST   /api/agent/conflicts/{id}/resolve          — bilateral
  * POST   /api/agent/conflicts/{id}/defer
  * POST   /api/agent/conflicts/{id}/dismiss

Uses TestClient + dependency_overrides for db/session. Chroma sync is
also overridden so tests don't reach the real chroma container.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-6.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 3 step 1-5.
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


# ── Fake conflict_review row ─────────────────────────────────────────────────


def _fake_conflict_row(
    *,
    status: str = "pending",
    severity: str = "HITL_REQUIRED",
    type_: str = "dose",
    resolution: dict | None = None,
):
    row = MagicMock()
    row.id = uuid.uuid4()
    row.type = type_
    row.severity = severity
    row.entity_label = "Drug"
    row.entity_key = "amoxicillin"
    row.relation_type = "DOSED_FOR_SPECIES"
    row.target_label = "Species"
    row.target_key = "cat"
    row.existing_doc_id = uuid.uuid4()
    row.existing_chunk_id = uuid.uuid4()
    row.existing_props = {"context": "10 mg/kg PO q12h"}
    row.incoming_doc_id = uuid.uuid4()
    row.incoming_chunk_id = uuid.uuid4()
    row.incoming_props = {"context": "20 mg/kg PO q24h"}
    row.status = status
    row.resolution = resolution
    row.resolved_by = None
    row.resolved_at = None
    row.note = None
    row.created_at = datetime(2026, 5, 24, 10, 0, tzinfo=timezone.utc)
    return row


# ── Session override helpers ────────────────────────────────────────────────


def _install_list_override(rows: list, total: int):
    sess = MagicMock()
    sess.execute = AsyncMock()
    count_result = MagicMock(); count_result.scalar_one = MagicMock(return_value=total)
    list_result = MagicMock()
    scalars = MagicMock(); scalars.all = MagicMock(return_value=rows)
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


def _install_resolve_override(
    conflict_row,
    existing_chunk_row=None,
    incoming_chunk_row=None,
    existing_doc_row=None,
    incoming_doc_row=None,
):
    """Multi-call override returning row for each query in sequence.

    Resolve flow needs: load conflict → maybe load existing chunk → maybe
    load incoming chunk → UPDATE conflict; we use side_effect list.
    """
    sess = MagicMock()
    sess.execute = AsyncMock()
    sess.commit = AsyncMock()
    sess.flush = AsyncMock()

    # First call: load conflict by id (scalar_one_or_none).
    first = MagicMock()
    first.scalar_one_or_none = MagicMock(return_value=conflict_row)

    # Subsequent calls: UPDATE statements — return a generic result.
    update_result = MagicMock(); update_result.rowcount = 1
    update_result.scalar_one_or_none = MagicMock(return_value=None)

    sess.execute.side_effect = [first, update_result, update_result, update_result, update_result]

    async def _override():
        yield sess

    app.dependency_overrides[get_session] = _override
    return sess


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _stub_chroma_sync(monkeypatch):
    """Block any attempt to reach the real Chroma collection during these
    unit tests. The api/conflicts module imports the helper lazily, so we
    patch on the module after import."""
    from vetdoc_agent.api import conflicts as conflicts_module

    def _stub_helper(*args, **kwargs):
        class _R:
            updated = len(args[1]) if len(args) >= 2 else 0
            missing = 0
        return _R()

    monkeypatch.setattr(conflicts_module, "sync_deprecated_chunks_to_chroma",
                        _stub_helper, raising=False)
    monkeypatch.setattr(conflicts_module, "_open_chroma_collection",
                        lambda: object(), raising=False)


# ── GET list ────────────────────────────────────────────────────────────────


def test_list_conflicts_default_filters_pending():
    rows = [_fake_conflict_row(status="pending"), _fake_conflict_row(status="pending")]
    _install_list_override(rows, total=2)

    client = TestClient(app)
    res = client.get("/api/agent/conflicts")
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    assert len(body["items"]) == 2
    item = body["items"][0]
    assert item["type"] == "dose"
    assert item["severity"] == "HITL_REQUIRED"
    assert item["status"] == "pending"
    assert item["entity_key"] == "amoxicillin"


def test_list_conflicts_pagination_obeys_limit_offset():
    _install_list_override([], total=100)
    client = TestClient(app)
    res = client.get("/api/agent/conflicts?limit=25&offset=50")
    assert res.status_code == 200
    body = res.json()
    assert body["limit"] == 25
    assert body["offset"] == 50


def test_list_conflicts_invalid_limit_rejected():
    _install_list_override([], total=0)
    client = TestClient(app)
    assert client.get("/api/agent/conflicts?limit=0").status_code == 422
    assert client.get("/api/agent/conflicts?limit=999").status_code == 422


# ── GET detail ──────────────────────────────────────────────────────────────


def test_get_conflict_detail_returns_bilateral_snapshots():
    row = _fake_conflict_row()
    _install_get_one_override(row)

    client = TestClient(app)
    res = client.get(f"/api/agent/conflicts/{row.id}")
    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(row.id)
    assert body["entity_key"] == "amoxicillin"
    assert "existing" in body
    assert "incoming" in body
    assert body["existing"]["chunk_id"] == str(row.existing_chunk_id)
    assert body["incoming"]["chunk_id"] == str(row.incoming_chunk_id)


def test_get_conflict_detail_404_on_missing_id():
    _install_get_one_override(None)
    client = TestClient(app)
    res = client.get(f"/api/agent/conflicts/{uuid.uuid4()}")
    assert res.status_code == 404


# ── POST resolve ────────────────────────────────────────────────────────────


def test_resolve_existing_archive_incoming_current_persists_correct_state():
    row = _fake_conflict_row(status="pending")
    _install_resolve_override(row)

    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{row.id}/resolve",
        json={"existing_action": "archive", "incoming_action": "current"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["resolution"]["existing_action"] == "archive"
    assert body["resolution"]["incoming_action"] == "current"


def test_resolve_both_current_keeps_both_active_uc5():
    """Spec UC5: both valid → existing=current, incoming=current. No chunk
    deprecation, but conflict gets status='resolved' to mark curator
    decided."""
    row = _fake_conflict_row(status="pending")
    _install_resolve_override(row)

    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{row.id}/resolve",
        json={"existing_action": "current", "incoming_action": "current"},
    )
    assert res.status_code == 200


def test_resolve_both_archive_rare_but_valid():
    row = _fake_conflict_row(status="pending")
    _install_resolve_override(row)

    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{row.id}/resolve",
        json={"existing_action": "archive", "incoming_action": "archive"},
    )
    assert res.status_code == 200


def test_resolve_rejects_invalid_action_values():
    _install_get_one_override(_fake_conflict_row())
    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{uuid.uuid4()}/resolve",
        json={"existing_action": "merge", "incoming_action": "current"},
    )
    assert res.status_code == 422


def test_resolve_404_on_missing_conflict_id():
    _install_get_one_override(None)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{uuid.uuid4()}/resolve",
        json={"existing_action": "archive", "incoming_action": "current"},
    )
    assert res.status_code == 404


def test_resolve_409_on_already_resolved_conflict():
    row = _fake_conflict_row(status="resolved")
    _install_get_one_override(row)

    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{row.id}/resolve",
        json={"existing_action": "archive", "incoming_action": "current"},
    )
    assert res.status_code == 409


def test_resolve_accepts_optional_note():
    row = _fake_conflict_row(status="pending")
    _install_resolve_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{row.id}/resolve",
        json={
            "existing_action": "archive", "incoming_action": "current",
            "note": "newer guideline supersedes",
        },
    )
    assert res.status_code == 200


# ── POST defer ──────────────────────────────────────────────────────────────


def test_defer_changes_status_to_deferred():
    row = _fake_conflict_row(status="pending")
    _install_resolve_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{row.id}/defer",
        json={"note": "ask vet next week"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "deferred"


def test_defer_works_without_note():
    row = _fake_conflict_row(status="pending")
    _install_resolve_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{row.id}/defer",
        json={},
    )
    assert res.status_code == 200


# ── POST dismiss ────────────────────────────────────────────────────────────


def test_dismiss_requires_note():
    """Per spec: dismiss is FALSE-POSITIVE marker; note is curator's
    justification for ignoring → mandatory."""
    row = _fake_conflict_row(status="pending")
    _install_resolve_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{row.id}/dismiss",
        json={},
    )
    assert res.status_code == 422


def test_dismiss_with_note_changes_status_to_dismissed():
    row = _fake_conflict_row(status="pending")
    _install_resolve_override(row)
    client = TestClient(app)
    res = client.post(
        f"/api/agent/conflicts/{row.id}/dismiss",
        json={"note": "spurious — taxonomy alias issue, PR opened"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "dismissed"
