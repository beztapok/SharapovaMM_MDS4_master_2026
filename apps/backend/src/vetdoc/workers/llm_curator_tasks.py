"""Phase 5 Sprint 4 — Celery task `llm_curator_full_pass`.

Orchestrates the four LLM curator passes (role / group / merge / metadata)
for one document, in order. Each underlying orchestrator
(`application/llm_curator.py`) is async + uses `AsyncSession`, but
Celery runs sync — we bridge with ``asyncio.run`` and the existing
`db/session.get_session_factory()`.

INV-9 cost-gate is enforced **inside every orchestrator entry** (see
D-4 in plan.md §11). This task adds a second layer: it also refuses
to start when ``documents.llm_skipped_reason`` is set (cost_too_high
| user_disabled | bedrock_outage) and ``llm_forced_run_at`` is NULL.

Pass ordering matters: role → group → merge run on every page,
metadata runs per-chunk and needs chunks to exist. The chunker is
NOT invoked here — Phase 1 keeps chunking gated behind curator
approval, so metadata pass only fires for documents already chunked
(rare on parse_pdf trigger, common on force-run).

See specs/phase-5-llm-curator/spec.md §0 (Sprint 4) and plan.md §13
Session Close.
"""

from __future__ import annotations

import asyncio
import logging
import traceback
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc.application.llm_curator import (
    CostGateBlocked,
    MetadataPassReport,
    PassReport,
    run_group_pass,
    run_merge_pass,
    run_metadata_pass,
    run_role_pass,
)
from vetdoc.infrastructure.db.models import ChunkORM, DocumentORM
from vetdoc.infrastructure.db.session import get_session_factory
from vetdoc.workers.celery_app import app

logger = logging.getLogger(__name__)


# Closed enum of reasons we refuse to run. ``cost_too_high`` is the
# tier-driven case; ``user_disabled`` is curator-initiated dismiss
# (UC5-8 dismiss path); ``bedrock_outage`` is the NFR-3 manual flag
# for sustained Bedrock unavailability. Any of these blocks an
# auto-run; only an explicit force-run (sets ``llm_forced_run_at``)
# can override.
_BLOCKING_SKIP_REASONS = {"cost_too_high", "user_disabled", "bedrock_outage"}


async def _run_all_passes(document_id: str) -> dict[str, Any]:
    """Async core — call from the sync Celery wrapper via asyncio.run.

    **Fresh engine per task** (Sprint 4.5 fix 2026-05-25): the
    module-cached ``get_engine()`` (lru_cache) creates an asyncpg
    engine bound to the event loop in use AT FIRST CALL. Celery's
    worker process invokes ``asyncio.run()`` per task, creating a
    NEW loop each time. After the second task call, the cached
    engine's pool references a closed loop → ``RuntimeError: Future
    attached to a different loop``. Fix: build a fresh engine inside
    the task and dispose at exit. Per-task overhead is one connection
    setup (~50ms) which is negligible against multi-minute Bedrock
    passes.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from vetdoc.config import get_settings

    settings = get_settings()
    engine = create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
    )
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    summary: dict[str, Any] = {
        "document_id": document_id,
        "role": None,
        "group": None,
        "merge": None,
        "metadata": None,
        "aborted_at": None,
        "aborted_reason": None,
    }

    try:
        async with factory() as session:
            # Re-check the skip flag inside the session — between enqueue
            # and worker pickup the curator could have set dismiss. We do
            # this once at the top; per-pass gate is enforced inside the
            # orchestrators themselves (D-4 defence-in-depth).
            doc = await session.scalar(
                select(DocumentORM).where(DocumentORM.id == document_id)
            )
            if doc is None:
                logger.warning("llm_curator_full_pass: document %s not found", document_id)
                summary["aborted_at"] = "preflight"
                summary["aborted_reason"] = "document_missing"
                return summary

            if (
                doc.llm_skipped_reason in _BLOCKING_SKIP_REASONS
                and doc.llm_forced_run_at is None
            ):
                logger.info(
                    "llm_curator_full_pass: skipping doc=%s reason=%s "
                    "(force-run not set)",
                    document_id, doc.llm_skipped_reason,
                )
                summary["aborted_at"] = "preflight"
                summary["aborted_reason"] = f"skipped:{doc.llm_skipped_reason}"
                return summary

            # Resume support — if role/group/merge already done (e.g. from
            # parse_pdf finalize), skip directly to metadata pass.
            already_done = set(
                (doc.llm_passes_completed or "").split(",")
            ) if doc.llm_passes_completed else set()

            # Pass 1 — role classification (FR-1).
            if "role" not in already_done:
                try:
                    role_report: PassReport = await run_role_pass(session, document_id)
                    await session.commit()
                    summary["role"] = _pass_report_to_dict(role_report)
                except CostGateBlocked as exc:
                    logger.warning(
                        "llm_curator_full_pass: cost gate blocked role pass (doc=%s): %s",
                        document_id, exc,
                    )
                    await session.rollback()
                    summary["aborted_at"] = "role"
                    summary["aborted_reason"] = "cost_gate_blocked"
                    return summary
                if role_report.aborted_reason:
                    summary["aborted_at"] = "role"
                    summary["aborted_reason"] = role_report.aborted_reason
                    return summary

            # Pass 2 — group hints (FR-2).
            if "group" not in already_done:
                try:
                    group_report: PassReport = await run_group_pass(session, document_id)
                    await session.commit()
                    summary["group"] = _pass_report_to_dict(group_report)
                except CostGateBlocked as exc:
                    logger.warning(
                        "llm_curator_full_pass: cost gate blocked group pass (doc=%s): %s",
                        document_id, exc,
                    )
                    await session.rollback()
                    summary["aborted_at"] = "group"
                    summary["aborted_reason"] = "cost_gate_blocked"
                    return summary
                if group_report.aborted_reason:
                    summary["aborted_at"] = "group"
                    summary["aborted_reason"] = group_report.aborted_reason
                    return summary

            # Pass 3 — merge hints (FR-3).
            if "merge" not in already_done:
                try:
                    merge_report: PassReport = await run_merge_pass(session, document_id)
                    await session.commit()
                    summary["merge"] = _pass_report_to_dict(merge_report)
                except CostGateBlocked as exc:
                    logger.warning(
                        "llm_curator_full_pass: cost gate blocked merge pass (doc=%s): %s",
                        document_id, exc,
                    )
                    await session.rollback()
                    summary["aborted_at"] = "merge"
                    summary["aborted_reason"] = "cost_gate_blocked"
                    return summary
                if merge_report.aborted_reason:
                    summary["aborted_at"] = "merge"
                    summary["aborted_reason"] = merge_report.aborted_reason
                    return summary

            # Pass 4 — metadata seeding (FR-4). Only fires if chunks exist;
            # on parse_pdf trigger they typically don't (curator chunks
            # later). Skipping here keeps the task idempotent — next call
            # after chunking picks up where this left off.
            chunk_count = await session.scalar(
                select(ChunkORM.id)
                .where(ChunkORM.document_id == document_id)
                .limit(1)
            )
            if chunk_count is None:
                logger.info(
                    "llm_curator_full_pass: doc=%s has no chunks yet — "
                    "metadata pass deferred. Re-trigger after chunking.",
                    document_id,
                )
                return summary

            try:
                metadata_report: MetadataPassReport = await run_metadata_pass(
                    session, document_id,
                )
                await session.commit()
                summary["metadata"] = _metadata_report_to_dict(metadata_report)
            except CostGateBlocked as exc:
                logger.warning(
                    "llm_curator_full_pass: cost gate blocked metadata pass (doc=%s): %s",
                    document_id, exc,
                )
                await session.rollback()
                summary["aborted_at"] = "metadata"
                summary["aborted_reason"] = "cost_gate_blocked"

        return summary
    finally:
        # Dispose engine so next task on same worker creates a fresh one
        # tied to its own event loop (see docstring rationale).
        await engine.dispose()


def _pass_report_to_dict(report: PassReport) -> dict[str, Any]:
    return {
        "kind": report.kind,
        "pages_total": report.pages_total,
        "pages_processed": report.pages_processed,
        "pages_failed": report.pages_failed,
        "total_cost_usd": round(report.total_cost_usd, 6),
        "aborted_reason": report.aborted_reason,
    }


def _metadata_report_to_dict(report: MetadataPassReport) -> dict[str, Any]:
    return {
        "kind": "metadata",
        "chunks_total": report.chunks_total,
        "chunks_processed": report.chunks_processed,
        "chunks_failed": report.chunks_failed,
        "total_cost_usd": round(report.total_cost_usd, 6),
        "aborted_reason": report.aborted_reason,
    }


@app.task(
    bind=True, queue="parsing",
    name="vetdoc.workers.llm_curator_tasks.llm_curator_full_pass",
)
def llm_curator_full_pass(self, document_id: str) -> dict[str, Any]:
    """Run all four LLM curator passes on a document in sequence.

    Returns a summary dict with one entry per pass (or ``None`` if
    the pass didn't run / was aborted before reaching it). Errors
    inside individual passes are isolated per-page/per-chunk by the
    orchestrators themselves — this wrapper only stops on
    ``CostGateBlocked`` (no Bedrock call should ever have happened
    if the gate fires) or a programming error.

    Idempotent: re-running on a partially-completed document picks
    up from the last unfinished pass via ``documents.llm_passes_completed``.
    """
    logger.info("llm_curator_full_pass: starting doc=%s", document_id)
    try:
        return asyncio.run(_run_all_passes(document_id))
    except Exception as exc:
        logger.exception(
            "llm_curator_full_pass: unhandled error doc=%s", document_id,
        )
        # Surface the traceback in the Celery result so the UI can show
        # "LLM task failed: <type>: <msg>". Do NOT mark documents.status
        # as failed — LLM is advisory (INV-9), heuristic path stays alive.
        return {
            "document_id": document_id,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc()[:2000],
        }
