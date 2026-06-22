"""Phase 5 LLM Curator API endpoints (Sprint 4).

Four endpoints surface the LLM curator state to the frontend:

  * ``GET  /documents/{id}/llm-curator/cost-estimate`` — FR-8 pure
    projection. Side-effect free. Used by the cost-estimate badge on
    DocumentDetail and as a pre-flight check before force-run.
  * ``GET  /documents/{id}/llm-curator/status`` — polling endpoint
    that returns the doc's current LLM curator lifecycle state
    (queued / running / complete / skipped / failed).
  * ``POST /documents/{id}/llm-curator/force-run`` — UC5-8 explicit
    override for red-tier documents. Sets ``llm_forced_run_at`` and
    enqueues ``llm_curator_full_pass`` with the $50 absolute ceiling.
  * ``PATCH /documents/{id}/llm-curator/dismiss`` — curator-initiated
    skip without force-run. Sets ``llm_skipped_reason="user_disabled"``.

All paths re-read ``parse_pages`` count from the DB so the estimate is
always grounded in the actual document, not a stale snapshot.

INV-9 cost-gate is upheld here AND inside ``llm_curator_full_pass``
itself (defence-in-depth, D-4): no Bedrock call can happen unless the
estimator has run AND tier allows it (or force-run authorized).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select

from vetdoc.api.deps import SessionDep
from vetdoc.core.llm_pricing import estimate_curator_cost
from vetdoc.infrastructure.db.models import DocumentORM, ParsePageORM
from vetdoc.schemas.llm_curator import (
    FORCE_RUN_CONFIRMATION_TEXT,
    CostBreakdownPayload,
    CostEstimateResponse,
    DismissResponse,
    ForceRunRequest,
    ForceRunResponse,
    LLMCuratorRunStatus,
    LLMCuratorStatusResponse,
    RunNowResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents", tags=["llm-curator"])


async def _load_document_or_404(
    session, document_id: UUID,
) -> DocumentORM:
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )
    return doc


async def _page_count(session, document_id: UUID) -> int:
    return await session.scalar(
        select(func.count(ParsePageORM.id)).where(
            ParsePageORM.document_id == document_id,
        )
    ) or 0


@router.get(
    "/{document_id}/llm-curator/cost-estimate",
    response_model=CostEstimateResponse,
)
async def get_cost_estimate(
    document_id: UUID, session: SessionDep,
) -> CostEstimateResponse:
    """Return the FR-8 cost estimate dict. Pure projection — no side
    effects, no API calls, no DB mutation. Safe to call repeatedly."""
    await _load_document_or_404(session, document_id)
    pages = await _page_count(session, document_id)
    est = estimate_curator_cost(pages)
    return CostEstimateResponse(
        estimate_usd=est.estimate_usd,
        tier=est.tier,
        pages=est.pages,
        passes=list(est.passes),
        estimated_input_tokens=est.estimated_input_tokens,
        estimated_output_tokens=est.estimated_output_tokens,
        breakdown=CostBreakdownPayload(
            role_pass_usd=est.breakdown.role_pass_usd,
            group_pass_usd=est.breakdown.group_pass_usd,
            metadata_pass_usd=est.breakdown.metadata_pass_usd,
        ),
        will_auto_run=est.will_auto_run,
    )


def _derive_status(doc: DocumentORM) -> LLMCuratorRunStatus:
    """Project the DocumentORM lifecycle columns into a single status
    enum the UI can render. ``not_started`` is the implicit default
    when neither estimate nor passes have any data on the row.

    Force-run wins: a force-run timestamp means the curator authorized
    the run irrespective of any (now-stale) ``skipped_reason``; the
    status should reflect the live progress, not the obsolete skip.
    """
    force_authorized = doc.llm_forced_run_at is not None

    if doc.llm_skipped_reason and not force_authorized:
        return "skipped"

    completed = [p for p in (doc.llm_passes_completed or "").split(",") if p]
    # The four pass kinds we expect; if all four landed, status=complete.
    if {"role", "group", "merge", "metadata"}.issubset(set(completed)):
        return "complete"

    # Estimate present + any actual cost recorded → running (work in progress).
    if (
        doc.llm_cost_estimate_usd is not None
        and (doc.llm_cost_actual_usd or 0.0) > 0.0
    ):
        return "running"

    # Estimate written but not yet running. Either auto-queued (no skip
    # reason) or force-run authorized (skip reason kept for audit).
    if doc.llm_cost_estimate_usd is not None and (
        doc.llm_skipped_reason is None or force_authorized
    ):
        return "queued"

    return "not_started"


@router.get(
    "/{document_id}/llm-curator/status",
    response_model=LLMCuratorStatusResponse,
)
async def get_llm_curator_status(
    document_id: UUID, session: SessionDep,
) -> LLMCuratorStatusResponse:
    """Polling endpoint. Returns the lifecycle state plus per-pass
    counters so the UI can render a progress bar."""
    doc = await _load_document_or_404(session, document_id)
    pages_total = await _page_count(session, document_id)

    # Pages-processed = parse_pages where any element_overrides entry
    # has override_type='llm_verdict' (role pass) OR llm_group_hints
    # is non-null. Pages-failed = page.llm_failed=True.
    pages_failed = await session.scalar(
        select(func.count(ParsePageORM.id)).where(
            ParsePageORM.document_id == document_id,
            ParsePageORM.llm_failed.is_(True),
        )
    ) or 0
    pages_processed = await session.scalar(
        select(func.count(ParsePageORM.id)).where(
            ParsePageORM.document_id == document_id,
            ParsePageORM.llm_group_hints.isnot(None),
        )
    ) or 0

    completed = [p for p in (doc.llm_passes_completed or "").split(",") if p]
    run_status = _derive_status(doc)

    return LLMCuratorStatusResponse(
        document_id=str(doc.id),
        status=run_status,
        cost_estimate_usd=doc.llm_cost_estimate_usd,
        cost_actual_usd=doc.llm_cost_actual_usd,
        skipped_reason=doc.llm_skipped_reason,  # type: ignore[arg-type]
        forced_run_at=doc.llm_forced_run_at,
        passes_completed=completed,
        pages_total=pages_total if pages_total else None,
        pages_processed=pages_processed if pages_total else None,
        pages_failed=pages_failed if pages_total else None,
    )


@router.post(
    "/{document_id}/llm-curator/force-run",
    response_model=ForceRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def force_run_llm_curator(
    document_id: UUID,
    payload: ForceRunRequest,
    session: SessionDep,
) -> ForceRunResponse:
    """UC5-8 — explicit curator override for a red-tier document.

    Two guards before enqueue:
      * Confirmation text must match exactly (typo-proofing).
      * Estimate must STILL be red tier — if a re-parse made it green/amber
        the curator should use the regular auto-flow, not force-run.
        (Force-run carries the $50 ceiling which is wrong for cheap docs.)
    """
    if payload.confirmation_text != FORCE_RUN_CONFIRMATION_TEXT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "confirmation_text must match exactly: "
                f"'{FORCE_RUN_CONFIRMATION_TEXT}'"
            ),
        )

    doc = await _load_document_or_404(session, document_id)
    pages = await _page_count(session, document_id)
    est = estimate_curator_cost(pages)
    if est.tier != "red":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Force-run rejected: current estimate is {est.tier} tier "
                f"(${est.estimate_usd:.2f}). Use the regular auto-run flow "
                f"instead — force-run is reserved for red-tier overrides."
            ),
        )

    # Record the force-run intent + clear skip reason so the worker
    # accepts the run. ``llm_cost_estimate_usd`` is refreshed in case
    # the parse-page count changed since parse_pdf finalize.
    now = datetime.now(timezone.utc)
    doc.llm_cost_estimate_usd = est.estimate_usd
    doc.llm_forced_run_at = now
    doc.llm_skipped_reason = None
    await session.flush()
    await session.commit()

    # Enqueue AFTER commit so the worker sees the force-run timestamp.
    # Import inside function to keep API import-time light (Celery
    # client connects to broker on import in some configurations).
    from vetdoc.workers.llm_curator_tasks import llm_curator_full_pass
    async_result = llm_curator_full_pass.delay(str(doc.id))

    logger.info(
        "llm-curator force-run: doc=%s estimate=$%.4f acknowledged=$%.4f task=%s",
        doc.id, est.estimate_usd, payload.acknowledged_estimate_usd, async_result.id,
    )

    return ForceRunResponse(
        document_id=str(doc.id),
        task_id=async_result.id,
        forced_run_at=now,
        acknowledged_estimate_usd=payload.acknowledged_estimate_usd,
    )


@router.post(
    "/{document_id}/llm-curator/run-now",
    response_model=RunNowResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def run_llm_curator_now(
    document_id: UUID,
    session: SessionDep,
) -> RunNowResponse:
    """Sprint 4.6.3 — manual trigger for the LLM curator after parse.

    Use case: ``llm_curator_enabled=False`` env var (or the document
    was previously dismissed) means ``parse_pdf`` finalize hook does
    NOT auto-enqueue the curator task. The curator needs an explicit
    UI action to start the LLM pass — that's this endpoint.

    Guards:
      * Estimate must be green or amber. Red tier requires the
        confirmation flow at ``/force-run`` (which carries the $50
        ceiling). Re-using ``run-now`` for red would let the curator
        bypass the cost-confirmation safety with one click.
      * INV-9 cost gate is still enforced inside the orchestrator
        itself (defence-in-depth, plan §11 D-4) — no Bedrock call
        happens unless the estimate is green/amber at task entry.

    Side effects:
      * Refreshes ``llm_cost_estimate_usd`` from the current page
        count.
      * Clears ``llm_skipped_reason`` so the worker accepts the run
        (e.g. dismissing the doc then changing your mind).
      * Enqueues ``llm_curator_full_pass(document_id)``.

    NB: green/amber path does NOT set ``llm_forced_run_at`` — that
    flag is reserved for the red-tier override semantic. Future
    callers of the orchestrator can distinguish "auto-runnable via
    standard cost-gate" from "curator paid the red-tier ceremony" by
    checking that field.
    """
    doc = await _load_document_or_404(session, document_id)
    pages = await _page_count(session, document_id)
    est = estimate_curator_cost(pages)
    if est.tier == "red":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"This document is red tier (${est.estimate_usd:.2f}). "
                f"Use the force-run flow (requires confirmation text) "
                f"instead of run-now."
            ),
        )

    doc.llm_cost_estimate_usd = est.estimate_usd
    doc.llm_skipped_reason = None
    await session.flush()
    await session.commit()

    from vetdoc.workers.llm_curator_tasks import llm_curator_full_pass
    async_result = llm_curator_full_pass.delay(str(doc.id))

    logger.info(
        "llm-curator run-now: doc=%s estimate=$%.4f tier=%s task=%s",
        doc.id, est.estimate_usd, est.tier, async_result.id,
    )

    return RunNowResponse(
        document_id=str(doc.id),
        task_id=async_result.id,
        estimate_usd=est.estimate_usd,
        tier=est.tier,
    )


@router.patch(
    "/{document_id}/llm-curator/dismiss",
    response_model=DismissResponse,
)
async def dismiss_llm_curator(
    document_id: UUID, session: SessionDep,
) -> DismissResponse:
    """Curator opts out of LLM curator for this document. Sets
    ``llm_skipped_reason="user_disabled"`` and clears any prior
    ``llm_forced_run_at`` (so a future re-trigger can either auto-run
    or force-run cleanly).
    """
    doc = await _load_document_or_404(session, document_id)
    doc.llm_skipped_reason = "user_disabled"
    doc.llm_forced_run_at = None
    await session.flush()
    await session.commit()

    logger.info("llm-curator dismiss: doc=%s set skipped_reason=user_disabled", doc.id)

    return DismissResponse(
        document_id=str(doc.id),
        skipped_reason="user_disabled",
    )
