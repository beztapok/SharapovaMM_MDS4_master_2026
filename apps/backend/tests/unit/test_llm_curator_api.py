"""Phase 5 Sprint 4 — LLM curator API endpoint unit tests.

Tests the 4 endpoints in ``api/llm_curator.py`` by calling them
directly with a mocked AsyncSession (avoids spinning up TestClient +
test DB for unit-grade coverage).

  * GET  cost-estimate    — FR-8 pure projection, no side effects.
  * GET  status           — derives ``LLMCuratorRunStatus`` from doc cols.
  * POST force-run        — UC5-8: confirmation guard + red-tier guard.
  * PATCH dismiss         — sets ``llm_skipped_reason="user_disabled"``.

The force-run path enqueues a Celery task, so the test asserts the
``.delay()`` call without actually contacting the broker.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from vetdoc.api import llm_curator as api_module
from vetdoc.schemas.llm_curator import (
    FORCE_RUN_CONFIRMATION_TEXT,
    ForceRunRequest,
)


def _make_doc(*, estimate=None, actual=None, skip_reason=None,
              forced_at=None, passes_completed=None):
    doc = MagicMock()
    doc.id = uuid4()
    doc.llm_cost_estimate_usd = estimate
    doc.llm_cost_actual_usd = actual
    doc.llm_skipped_reason = skip_reason
    doc.llm_forced_run_at = forced_at
    doc.llm_passes_completed = passes_completed
    return doc


def _make_session(doc=None, pages_count=44, pages_failed=0, pages_processed=44):
    """Compose an AsyncSession mock that returns ``doc`` from get() and
    fakes the count scalar queries used by /status."""
    session = MagicMock()
    session.get = AsyncMock(return_value=doc)
    # scalar() is called multiple times in /status — for total / failed /
    # processed. Order matches the body of get_llm_curator_status.
    session.scalar = AsyncMock(side_effect=[pages_count, pages_failed, pages_processed])
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    return session


# ─────────────────────────── GET cost-estimate ───────────────────────────────


class TestCostEstimateEndpoint:
    async def test_404_when_document_missing(self):
        session = MagicMock()
        session.get = AsyncMock(return_value=None)
        with pytest.raises(HTTPException) as exc:
            await api_module.get_cost_estimate(uuid4(), session)
        assert exc.value.status_code == 404

    async def test_green_tier_small_book(self):
        """44-page ESCCAP GL5 → ~$0.53 → green tier."""
        doc = _make_doc()
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.scalar = AsyncMock(return_value=44)

        resp = await api_module.get_cost_estimate(doc.id, session)

        assert resp.tier == "green"
        assert resp.pages == 44
        assert resp.will_auto_run is True
        assert 0.4 < resp.estimate_usd < 0.7  # ~$0.53 ± headroom
        assert resp.passes == ["role", "group", "metadata"]

    async def test_red_tier_large_book(self):
        """1500-page Small Animal IM → ~$18 → red tier, no auto-run."""
        doc = _make_doc()
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.scalar = AsyncMock(return_value=1500)

        resp = await api_module.get_cost_estimate(doc.id, session)
        assert resp.tier == "red"
        assert resp.will_auto_run is False
        assert resp.estimate_usd > 10.0

    async def test_breakdown_per_pass(self):
        doc = _make_doc()
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.scalar = AsyncMock(return_value=100)

        resp = await api_module.get_cost_estimate(doc.id, session)
        # All three passes should report non-zero cost when default.
        assert resp.breakdown.role_pass_usd > 0
        assert resp.breakdown.group_pass_usd > 0
        assert resp.breakdown.metadata_pass_usd > 0
        # Sum matches estimate (within float precision).
        total = (
            resp.breakdown.role_pass_usd
            + resp.breakdown.group_pass_usd
            + resp.breakdown.metadata_pass_usd
        )
        assert abs(total - resp.estimate_usd) < 1e-6


# ─────────────────────────── GET status ──────────────────────────────────────


class TestStatusEndpoint:
    async def test_not_started_when_no_estimate(self):
        doc = _make_doc()
        session = _make_session(doc=doc)
        resp = await api_module.get_llm_curator_status(doc.id, session)
        assert resp.status == "not_started"
        assert resp.cost_estimate_usd is None

    async def test_queued_when_estimate_set_no_actual(self):
        doc = _make_doc(estimate=0.53)
        session = _make_session(doc=doc)
        resp = await api_module.get_llm_curator_status(doc.id, session)
        assert resp.status == "queued"
        assert resp.cost_estimate_usd == 0.53

    async def test_running_when_actual_cost_present(self):
        doc = _make_doc(estimate=0.53, actual=0.10)
        session = _make_session(doc=doc)
        resp = await api_module.get_llm_curator_status(doc.id, session)
        assert resp.status == "running"

    async def test_complete_when_all_passes_done(self):
        doc = _make_doc(
            estimate=0.53, actual=0.50,
            passes_completed="role,group,merge,metadata",
        )
        session = _make_session(doc=doc)
        resp = await api_module.get_llm_curator_status(doc.id, session)
        assert resp.status == "complete"
        assert set(resp.passes_completed) == {"role", "group", "merge", "metadata"}

    async def test_skipped_when_skip_reason_no_force_run(self):
        doc = _make_doc(skip_reason="cost_too_high")
        session = _make_session(doc=doc)
        resp = await api_module.get_llm_curator_status(doc.id, session)
        assert resp.status == "skipped"
        assert resp.skipped_reason == "cost_too_high"

    async def test_not_skipped_when_force_run_set_even_with_skip_reason(self):
        """Force-run wins over stored skip reason — surfaces as queued/running."""
        doc = _make_doc(
            estimate=18.0,
            skip_reason="cost_too_high",
            forced_at=datetime.now(timezone.utc),
        )
        session = _make_session(doc=doc)
        resp = await api_module.get_llm_curator_status(doc.id, session)
        assert resp.status == "queued"
        assert resp.forced_run_at is not None


# ─────────────────────────── POST force-run ──────────────────────────────────


class TestForceRunEndpoint:
    async def test_rejects_bad_confirmation_text(self):
        doc = _make_doc()
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.scalar = AsyncMock(return_value=1500)

        req = ForceRunRequest(
            acknowledged_estimate_usd=18.0,
            confirmation_text="i understand",  # wrong
        )
        with pytest.raises(HTTPException) as exc:
            await api_module.force_run_llm_curator(doc.id, req, session)
        assert exc.value.status_code == 400
        assert "exactly" in exc.value.detail

    async def test_rejects_non_red_tier(self):
        """Green tier doesn't need force-run — endpoint refuses to
        spend the $50 ceiling on a $0.50 estimate."""
        doc = _make_doc()
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.scalar = AsyncMock(return_value=44)  # → green tier

        req = ForceRunRequest(
            acknowledged_estimate_usd=0.53,
            confirmation_text=FORCE_RUN_CONFIRMATION_TEXT,
        )
        with pytest.raises(HTTPException) as exc:
            await api_module.force_run_llm_curator(doc.id, req, session)
        assert exc.value.status_code == 409
        assert "green" in exc.value.detail

    async def test_red_tier_force_run_enqueues_and_sets_forced_at(self):
        """UC5-8 happy path. After commit, the curator's force-run is
        recorded and the Celery task is enqueued for processing."""
        doc = _make_doc()
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.scalar = AsyncMock(return_value=1500)  # → red tier
        session.flush = AsyncMock()
        session.commit = AsyncMock()

        req = ForceRunRequest(
            acknowledged_estimate_usd=18.0,
            confirmation_text=FORCE_RUN_CONFIRMATION_TEXT,
        )
        with patch(
            "vetdoc.workers.llm_curator_tasks.llm_curator_full_pass.delay",
        ) as enqueue:
            enqueue.return_value = MagicMock(id="task-abc-123")
            resp = await api_module.force_run_llm_curator(doc.id, req, session)

        enqueue.assert_called_once_with(str(doc.id))
        assert resp.task_id == "task-abc-123"
        assert resp.acknowledged_estimate_usd == 18.0
        # Doc mutation persisted.
        assert doc.llm_forced_run_at is not None
        assert doc.llm_skipped_reason is None
        # Refreshed estimate was written.
        assert doc.llm_cost_estimate_usd is not None
        session.commit.assert_awaited()


# ─────────────────────────── PATCH dismiss ───────────────────────────────────


class TestDismissEndpoint:
    async def test_sets_user_disabled(self):
        doc = _make_doc(estimate=0.53)
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.flush = AsyncMock()
        session.commit = AsyncMock()

        resp = await api_module.dismiss_llm_curator(doc.id, session)
        assert doc.llm_skipped_reason == "user_disabled"
        assert resp.skipped_reason == "user_disabled"
        session.commit.assert_awaited()

    async def test_clears_prior_force_run(self):
        """Dismissing after a previous force-run should clear the
        timestamp so a fresh force-run later is not implicitly authorized."""
        doc = _make_doc(forced_at=datetime.now(timezone.utc))
        session = MagicMock()
        session.get = AsyncMock(return_value=doc)
        session.flush = AsyncMock()
        session.commit = AsyncMock()

        await api_module.dismiss_llm_curator(doc.id, session)
        assert doc.llm_forced_run_at is None

    async def test_404_when_document_missing(self):
        session = MagicMock()
        session.get = AsyncMock(return_value=None)
        with pytest.raises(HTTPException) as exc:
            await api_module.dismiss_llm_curator(uuid4(), session)
        assert exc.value.status_code == 404
