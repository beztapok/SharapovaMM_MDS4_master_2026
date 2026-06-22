"""Phase 1 UX-polish FR-UX12 / FR-UX13 — parse progress + reconcile.

Covers the watchdog logic for stuck-parsing recovery:

  * ``_build_progress_snapshot`` — derives ``is_stuck``,
    ``seconds_since_heartbeat`` from DocumentORM state.
  * ``get_parse_progress`` endpoint — returns the snapshot, never
    mutates DB.
  * ``reconcile_parsing`` endpoint — flips a stuck row to ``failed``
    after passing all three guards (status=parsing, heartbeat stale,
    task not active in Celery). Returns 409 otherwise.

These guards encode the FR-UX13 acceptance criteria AC-UX13.1 / .2 / .3.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from vetdoc.api import documents as api_mod


def _make_doc(*, status="parsing", task_id=None, progress=None,
              updated_at=None, error=None):
    doc = MagicMock()
    doc.id = uuid4()
    doc.status = status
    doc.celery_task_id = task_id
    doc.parse_progress = progress
    doc.updated_at = updated_at or datetime.now(timezone.utc)
    doc.error = error
    return doc


def _ts_ago(seconds: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(seconds=seconds)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


# ─────────────────── _build_progress_snapshot ────────────────────────────────


class TestBuildProgressSnapshot:
    """Pure helper — every other endpoint composes this. Test the
    full matrix of (status × heartbeat age × active task) here."""

    def test_no_heartbeat_uses_updated_at_fallback(self):
        doc = _make_doc(progress=None, updated_at=_ts_ago(10))
        snap = api_mod._build_progress_snapshot(doc)
        assert snap.current is None
        assert snap.last_heartbeat_at is None
        # fallback: seconds_since_heartbeat from documents.updated_at
        assert snap.seconds_since_heartbeat is not None
        assert 8 < snap.seconds_since_heartbeat < 30
        assert snap.is_stuck is False  # fresh upload

    def test_fresh_heartbeat_not_stuck(self):
        doc = _make_doc(progress={
            "current": 12, "total": 44, "percent": 27,
            "updated_at": _iso(_ts_ago(15)),
        })
        snap = api_mod._build_progress_snapshot(doc)
        assert snap.current == 12
        assert snap.total == 44
        assert snap.percent == 27
        assert snap.seconds_since_heartbeat is not None
        assert 10 < snap.seconds_since_heartbeat < 30
        assert snap.is_stuck is False

    def test_stale_heartbeat_no_active_task_is_stuck(self):
        """The canonical stuck case — 45 min since heartbeat, task not
        in Celery active list. is_stuck=True so UI shows reconcile CTA."""
        doc = _make_doc(
            status="parsing",
            task_id="abc-task-1",
            progress={
                "current": 5, "total": 1500, "percent": 0,
                "updated_at": _iso(_ts_ago(45 * 60)),
            },
        )
        snap = api_mod._build_progress_snapshot(
            doc, active_task_ids={"other-task-2"},
        )
        assert snap.is_stuck is True

    def test_stale_heartbeat_with_active_task_not_stuck(self):
        """Worker is still owning the task even though heartbeat is old
        (maybe stuck on a single huge page). Don't flip to failed —
        let it keep going. Curator can still manually delete if needed."""
        doc = _make_doc(
            status="parsing",
            task_id="abc-task-1",
            progress={
                "current": 5, "total": 1500, "percent": 0,
                "updated_at": _iso(_ts_ago(45 * 60)),
            },
        )
        snap = api_mod._build_progress_snapshot(
            doc, active_task_ids={"abc-task-1"},
        )
        assert snap.is_stuck is False

    def test_terminal_status_never_stuck(self):
        """Parsed/failed docs are never 'stuck' — they're done."""
        for terminal in ("parsed", "parse_approved", "failed", "pushed"):
            doc = _make_doc(
                status=terminal,
                progress={
                    "current": 100, "total": 100, "percent": 100,
                    "updated_at": _iso(_ts_ago(99999)),  # very old
                },
            )
            snap = api_mod._build_progress_snapshot(doc, active_task_ids=set())
            assert snap.is_stuck is False, f"{terminal} flagged as stuck"

    def test_default_active_task_ids_skips_celery_check(self):
        """When caller didn't pass active_task_ids (e.g. progress
        endpoint avoids the inspect call), staleness alone decides."""
        doc = _make_doc(
            status="parsing",
            task_id="abc",
            progress={
                "current": 5, "total": 1500, "percent": 0,
                "updated_at": _iso(_ts_ago(45 * 60)),
            },
        )
        snap = api_mod._build_progress_snapshot(doc, active_task_ids=None)
        assert snap.is_stuck is True  # stale enough; no inspect override

    def test_just_below_threshold_not_stuck(self):
        """29 minutes < 30 min cutoff — still parsing in good faith."""
        doc = _make_doc(
            status="parsing",
            progress={
                "current": 5, "total": 1500, "percent": 0,
                "updated_at": _iso(_ts_ago(29 * 60)),
            },
        )
        snap = api_mod._build_progress_snapshot(doc, active_task_ids=set())
        assert snap.is_stuck is False


# ─────────────────── GET /parse-progress endpoint ────────────────────────────


class TestParseProgressEndpoint:
    async def test_404_when_document_missing(self):
        session = MagicMock()
        session.get = AsyncMock(return_value=None)
        with pytest.raises(HTTPException) as exc:
            await api_mod.get_parse_progress(uuid4(), session)
        assert exc.value.status_code == 404

    async def test_returns_snapshot_no_db_mutation(self):
        """Side-effect-free contract — no flush/commit/inspect calls."""
        doc = _make_doc(progress={
            "current": 12, "total": 44, "percent": 27,
            "updated_at": _iso(_ts_ago(5)),
        })
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        # Make commit/flush blow up if called — they shouldn't be.
        session.commit = AsyncMock(side_effect=AssertionError("must not commit"))
        session.flush = AsyncMock(side_effect=AssertionError("must not flush"))

        resp = await api_mod.get_parse_progress(doc.id, session)
        assert resp.current == 12
        assert resp.total == 44
        assert resp.is_stuck is False
        session.commit.assert_not_called()
        session.flush.assert_not_called()


# ─────────────────── POST /reconcile-parsing endpoint ────────────────────────


class TestReconcileEndpoint:
    async def test_404_when_document_missing(self):
        session = MagicMock()
        session.get = AsyncMock(return_value=None)
        with pytest.raises(HTTPException) as exc:
            await api_mod.reconcile_parsing(uuid4(), session)
        assert exc.value.status_code == 404

    async def test_409_when_status_already_terminal(self):
        doc = _make_doc(status="parsed")
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        with pytest.raises(HTTPException) as exc:
            await api_mod.reconcile_parsing(doc.id, session)
        assert exc.value.status_code == 409
        assert "parsed" in exc.value.detail

    async def test_409_when_heartbeat_fresh(self):
        """AC-UX13.2: fresh heartbeat → reconcile rejected."""
        doc = _make_doc(
            status="parsing",
            task_id="abc-1",
            progress={
                "current": 12, "total": 44, "percent": 27,
                "updated_at": _iso(_ts_ago(60)),  # 1 min ago — fresh
            },
        )
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        with (
            patch.object(api_mod, "_inspect_celery_active_task_ids",
                         return_value=set()),
            pytest.raises(HTTPException) as exc,
        ):
            await api_mod.reconcile_parsing(doc.id, session)
        assert exc.value.status_code == 409
        # Doc was NOT mutated.
        assert doc.status == "parsing"

    async def test_409_when_task_still_active(self):
        """Heartbeat old but worker still owns the task → don't flip."""
        doc = _make_doc(
            status="parsing",
            task_id="abc-1",
            progress={
                "current": 5, "total": 1500, "percent": 0,
                "updated_at": _iso(_ts_ago(45 * 60)),
            },
        )
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        with (
            patch.object(api_mod, "_inspect_celery_active_task_ids",
                         return_value={"abc-1"}),
            pytest.raises(HTTPException) as exc,
        ):
            await api_mod.reconcile_parsing(doc.id, session)
        assert exc.value.status_code == 409
        assert doc.status == "parsing"

    async def test_flips_stuck_doc_to_failed(self):
        """AC-UX13.1: stuck doc gets flipped to failed with audit reason."""
        doc = _make_doc(
            status="parsing",
            task_id="abc-1",
            progress={
                "current": 5, "total": 1500, "percent": 0,
                "updated_at": _iso(_ts_ago(45 * 60)),
            },
        )
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        with patch.object(
            api_mod, "_inspect_celery_active_task_ids",
            return_value={"other-task"},
        ):
            resp = await api_mod.reconcile_parsing(doc.id, session)

        assert resp.previous_status == "parsing"
        assert resp.new_status == "failed"
        assert doc.status == "failed"
        assert doc.error is not None
        assert "interrupted" in doc.error.lower()
        # celery_task_id cleared so a future retry doesn't confuse the
        # reconcile inspect.
        assert doc.celery_task_id is None
        session.commit.assert_awaited()

    async def test_celery_inspect_failure_treated_as_no_active(self):
        """Broker down → empty set → if heartbeat stale, still reconcile.
        The 30-min staleness check is the primary signal."""
        doc = _make_doc(
            status="parsing",
            task_id="abc-1",
            progress={
                "current": 5, "total": 1500, "percent": 0,
                "updated_at": _iso(_ts_ago(45 * 60)),
            },
        )
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        # Make inspect raise (simulating broker failure).
        with patch.object(
            api_mod, "_inspect_celery_active_task_ids",
            return_value=set(),  # _inspect already returns set() on exception
        ):
            resp = await api_mod.reconcile_parsing(doc.id, session)
        assert resp.new_status == "failed"


# ─────────────────── parse_pdf heartbeat constant ────────────────────────────


class TestHeartbeatCadence:
    def test_heartbeat_constant_is_sane(self):
        """N=5 chosen so a 50-page book shows 10 heartbeats, a 1500-page
        textbook shows 300. Both reasonable for the UI."""
        from vetdoc.workers.parsing_tasks import HEARTBEAT_EVERY_PAGES
        assert 1 <= HEARTBEAT_EVERY_PAGES <= 20
