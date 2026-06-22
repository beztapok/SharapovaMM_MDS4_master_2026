"""Phase 5 Sprint 4 — Celery task ``llm_curator_full_pass`` orchestration tests.

Tests the **wrapper** that chains the 4 LLM curator passes (role /
group / merge / metadata). The individual passes are tested in
``test_llm_curator_orchestration.py``; here we focus on the wrapper's
control flow:

  * Preflight skip when blocking ``llm_skipped_reason`` is set without
    force-run (INV-9 enforcement at the task-entry layer).
  * Happy-path: all 4 passes called in order.
  * Abort propagation: if pass N returns ``aborted_reason``, passes
    N+1.. are not called.
  * Metadata pass deferred when no chunks yet.
  * Cost-gate exception inside a pass stops the chain cleanly.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from vetdoc.application.llm_curator import (
    CostGateBlocked,
    MetadataPassReport,
    PassReport,
)
from vetdoc.workers import llm_curator_tasks


# ─────────────────────────── helpers ─────────────────────────────────────────


def _make_doc(*, skip_reason=None, forced_at=None):
    doc = MagicMock()
    doc.id = uuid4()
    doc.llm_skipped_reason = skip_reason
    doc.llm_forced_run_at = forced_at
    return doc


def _good_pass(kind: str) -> PassReport:
    return PassReport(
        kind=kind,
        document_id=uuid4(),
        pages_total=10,
        pages_processed=10,
        pages_failed=0,
        total_cost_usd=0.05,
        aborted_reason=None,
    )


def _aborted_pass(kind: str, reason: str = "runaway") -> PassReport:
    return PassReport(
        kind=kind,
        document_id=uuid4(),
        pages_total=10,
        pages_processed=4,
        pages_failed=0,
        total_cost_usd=10.0,
        aborted_reason=reason,
    )


def _good_metadata() -> MetadataPassReport:
    return MetadataPassReport(
        document_id=uuid4(),
        chunks_total=20,
        chunks_processed=20,
        chunks_failed=0,
        total_cost_usd=0.10,
        aborted_reason=None,
    )


class _AsyncCtxSession:
    """async-context-manager wrapper around a MagicMock AsyncSession.

    Mirrors what ``async with session_factory() as session:`` produces
    in the orchestrator code.
    """
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _patch_factory(session_mock):
    """Patch get_session_factory so ``factory()`` returns a ctx-mgr
    yielding ``session_mock``."""
    factory_callable = MagicMock(return_value=_AsyncCtxSession(session_mock))
    return patch.object(
        llm_curator_tasks, "get_session_factory",
        return_value=factory_callable,
    )


# ─────────────────────────── Preflight skip ──────────────────────────────────


class TestPreflightSkip:
    """Wrapper refuses to start when doc is marked skipped and not
    explicitly force-run authorized."""

    @pytest.mark.parametrize("reason", [
        "cost_too_high", "user_disabled", "bedrock_outage",
    ])
    async def test_blocking_reason_aborts_without_force_run(self, reason):
        doc = _make_doc(skip_reason=reason, forced_at=None)
        session = MagicMock()
        session.scalar = AsyncMock(return_value=doc)

        with _patch_factory(session):
            summary = await llm_curator_tasks._run_all_passes(str(doc.id))

        assert summary["aborted_at"] == "preflight"
        assert summary["aborted_reason"] == f"skipped:{reason}"
        # No pass should have been invoked.
        assert summary["role"] is None
        assert summary["group"] is None
        assert summary["merge"] is None
        assert summary["metadata"] is None

    async def test_blocking_reason_overridden_by_force_run(self):
        """``llm_forced_run_at`` opens the gate even with skip_reason set."""
        doc = _make_doc(
            skip_reason="cost_too_high",
            forced_at=datetime.now(timezone.utc),
        )
        session = MagicMock()
        session.scalar = AsyncMock(side_effect=[doc, None])  # doc, then no-chunks
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        with (
            _patch_factory(session),
            patch.object(llm_curator_tasks, "run_role_pass",
                         AsyncMock(return_value=_good_pass("role"))) as role_p,
            patch.object(llm_curator_tasks, "run_group_pass",
                         AsyncMock(return_value=_good_pass("group"))),
            patch.object(llm_curator_tasks, "run_merge_pass",
                         AsyncMock(return_value=_good_pass("merge"))),
        ):
            summary = await llm_curator_tasks._run_all_passes(str(doc.id))

        assert summary["aborted_at"] is None
        role_p.assert_awaited_once()
        assert summary["role"]["kind"] == "role"

    async def test_missing_document_aborts(self):
        session = MagicMock()
        session.scalar = AsyncMock(return_value=None)
        with _patch_factory(session):
            summary = await llm_curator_tasks._run_all_passes(str(uuid4()))
        assert summary["aborted_at"] == "preflight"
        assert summary["aborted_reason"] == "document_missing"


# ─────────────────────────── Happy path ─────────────────────────────────────


class TestHappyPath:
    async def test_all_four_passes_run_when_chunks_exist(self):
        doc = _make_doc()
        chunk_id = uuid4()
        session = MagicMock()
        session.scalar = AsyncMock(side_effect=[doc, chunk_id])
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        with (
            _patch_factory(session),
            patch.object(llm_curator_tasks, "run_role_pass",
                         AsyncMock(return_value=_good_pass("role"))) as role_p,
            patch.object(llm_curator_tasks, "run_group_pass",
                         AsyncMock(return_value=_good_pass("group"))) as group_p,
            patch.object(llm_curator_tasks, "run_merge_pass",
                         AsyncMock(return_value=_good_pass("merge"))) as merge_p,
            patch.object(llm_curator_tasks, "run_metadata_pass",
                         AsyncMock(return_value=_good_metadata())) as md_p,
        ):
            summary = await llm_curator_tasks._run_all_passes(str(doc.id))

        # All four passes invoked.
        role_p.assert_awaited_once()
        group_p.assert_awaited_once()
        merge_p.assert_awaited_once()
        md_p.assert_awaited_once()
        # Summary populated for each.
        assert summary["role"]["kind"] == "role"
        assert summary["group"]["kind"] == "group"
        assert summary["merge"]["kind"] == "merge"
        assert summary["metadata"]["kind"] == "metadata"
        assert summary["metadata"]["chunks_total"] == 20
        assert summary["aborted_at"] is None
        # Commit called after each pass.
        assert session.commit.await_count == 4

    async def test_no_chunks_skips_metadata(self):
        """Common case after parse_pdf: chunks don't exist yet, so
        metadata pass is deferred. Wrapper still returns success — the
        next trigger (post-chunk) picks it up."""
        doc = _make_doc()
        session = MagicMock()
        session.scalar = AsyncMock(side_effect=[doc, None])  # doc, then NO chunk_id
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        with (
            _patch_factory(session),
            patch.object(llm_curator_tasks, "run_role_pass",
                         AsyncMock(return_value=_good_pass("role"))),
            patch.object(llm_curator_tasks, "run_group_pass",
                         AsyncMock(return_value=_good_pass("group"))),
            patch.object(llm_curator_tasks, "run_merge_pass",
                         AsyncMock(return_value=_good_pass("merge"))),
            patch.object(llm_curator_tasks, "run_metadata_pass",
                         AsyncMock(return_value=_good_metadata())) as md_p,
        ):
            summary = await llm_curator_tasks._run_all_passes(str(doc.id))

        md_p.assert_not_awaited()
        assert summary["metadata"] is None
        assert summary["aborted_at"] is None


# ─────────────────────────── Abort propagation ───────────────────────────────


class TestAbortPropagation:
    async def test_role_pass_runaway_stops_chain(self):
        doc = _make_doc()
        session = MagicMock()
        session.scalar = AsyncMock(return_value=doc)
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        with (
            _patch_factory(session),
            patch.object(llm_curator_tasks, "run_role_pass",
                         AsyncMock(return_value=_aborted_pass("role", "runaway"))),
            patch.object(llm_curator_tasks, "run_group_pass",
                         AsyncMock(return_value=_good_pass("group"))) as group_p,
            patch.object(llm_curator_tasks, "run_merge_pass",
                         AsyncMock(return_value=_good_pass("merge"))) as merge_p,
            patch.object(llm_curator_tasks, "run_metadata_pass",
                         AsyncMock(return_value=_good_metadata())) as md_p,
        ):
            summary = await llm_curator_tasks._run_all_passes(str(doc.id))

        # group/merge/metadata MUST NOT be called.
        group_p.assert_not_awaited()
        merge_p.assert_not_awaited()
        md_p.assert_not_awaited()
        assert summary["aborted_at"] == "role"
        assert summary["aborted_reason"] == "runaway"

    async def test_cost_gate_exception_in_role_aborts(self):
        """When the orchestrator's _check_cost_gate raises, the wrapper
        catches it cleanly + reports aborted_reason='cost_gate_blocked'.
        Key AC-10 protection at the wrapper layer (defence-in-depth)."""
        doc = _make_doc()
        session = MagicMock()
        session.scalar = AsyncMock(return_value=doc)
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        with (
            _patch_factory(session),
            patch.object(
                llm_curator_tasks, "run_role_pass",
                AsyncMock(side_effect=CostGateBlocked("estimate missing")),
            ),
            patch.object(llm_curator_tasks, "run_group_pass",
                         AsyncMock(return_value=_good_pass("group"))) as group_p,
        ):
            summary = await llm_curator_tasks._run_all_passes(str(doc.id))

        group_p.assert_not_awaited()
        assert summary["aborted_at"] == "role"
        assert summary["aborted_reason"] == "cost_gate_blocked"
        session.rollback.assert_awaited()

    async def test_merge_pass_runaway_stops_metadata(self):
        doc = _make_doc()
        session = MagicMock()
        session.scalar = AsyncMock(return_value=doc)
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        with (
            _patch_factory(session),
            patch.object(llm_curator_tasks, "run_role_pass",
                         AsyncMock(return_value=_good_pass("role"))),
            patch.object(llm_curator_tasks, "run_group_pass",
                         AsyncMock(return_value=_good_pass("group"))),
            patch.object(
                llm_curator_tasks, "run_merge_pass",
                AsyncMock(return_value=_aborted_pass("merge", "document_failed")),
            ),
            patch.object(llm_curator_tasks, "run_metadata_pass",
                         AsyncMock(return_value=_good_metadata())) as md_p,
        ):
            summary = await llm_curator_tasks._run_all_passes(str(doc.id))

        md_p.assert_not_awaited()
        assert summary["aborted_at"] == "merge"
        assert summary["aborted_reason"] == "document_failed"


# ─────────────────────────── Sync Celery entry point ─────────────────────────


class TestCelerySyncEntry:
    def test_unhandled_exception_returns_error_dict_not_raises(self):
        """Wrapper must catch programming errors so a stuck task
        doesn't fail forever in Celery's retry loop. The summary dict
        carries the error so the UI can display it."""
        # asyncio.run inside the task — patch the inner coroutine to
        # raise so we hit the outer except.
        with patch.object(
            llm_curator_tasks, "_run_all_passes",
            AsyncMock(side_effect=RuntimeError("simulated bug")),
        ):
            # Call as plain function (Celery binds self).
            result = llm_curator_tasks.llm_curator_full_pass.run(str(uuid4()))

        assert "error" in result
        assert "RuntimeError" in result["error"]
        assert "traceback" in result
