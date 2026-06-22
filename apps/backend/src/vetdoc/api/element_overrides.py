"""Reviewer corrections for individual parsed elements.

Endpoints under `/documents/{document_id}/pages/{page_number}/`:

  PATCH .../elements/{element_index}/type       — change Docling label
  PATCH .../elements/{element_index}/inclusion  — toggle include_in_chunks
  POST  .../re-parse-region                     — enqueue Celery re-parse
"""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from uuid import uuid4

from sqlalchemy import select

from vetdoc.api.deps import SessionDep
from vetdoc.application.override_element import (
    OverrideError,
    override_element_type,
    toggle_element_inclusion,
)
from vetdoc.config import get_settings
from vetdoc.domain.element_override import (
    OverrideType,
    make_region_hint_record,
    pending_region_hints,
    region_hints as all_region_hints,
)
from vetdoc.infrastructure.db.models import ParsePageORM
from vetdoc.schemas.element_overrides import (
    AddHintAndApplyResponse,
    ApplyHintsResponse,
    DeleteHintAndApplyResponse,
    InclusionToggleRequest,
    InclusionToggleResponse,
    RegionHintRead,
    RegionHintRequest,
    RegionHintsList,
    ReparseRegionRequest,
    ReparseRegionResponse,
    TypeOverrideRequest,
    TypeOverrideResponse,
)

logger = logging.getLogger(__name__)

# Per-element endpoints (type/inclusion) live under /elements/{i};
# the region re-parse endpoint sits one level up (operates on the page,
# not an existing element).
router = APIRouter(
    prefix="/documents/{document_id}/pages/{page_number}/elements",
    tags=["element-overrides"],
)
page_router = APIRouter(
    prefix="/documents/{document_id}/pages/{page_number}",
    tags=["element-overrides"],
)


@router.patch("/{element_index}/type", response_model=TypeOverrideResponse)
async def patch_element_type(
    document_id: UUID,
    page_number: int,
    element_index: int,
    payload: TypeOverrideRequest,
    session: SessionDep,
) -> TypeOverrideResponse:
    try:
        result = await override_element_type(
            session,
            document_id=document_id,
            page_no=page_number,
            element_index=element_index,
            new_label=payload.new_label,
            reason=payload.reason,
            create_rule=payload.create_correction_rule,
            rule_description=payload.rule_description,
        )
    except OverrideError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return TypeOverrideResponse(
        element_index=element_index,
        self_ref=result["self_ref"],
        old_label=result["old_label"],
        new_label=result["new_label"],
        rule_id=UUID(result["rule_id"]) if result.get("rule_id") else None,
        rule_created=bool(result.get("rule_id")),
    )


@router.patch("/{element_index}/inclusion", response_model=InclusionToggleResponse)
async def patch_element_inclusion(
    document_id: UUID,
    page_number: int,
    element_index: int,
    payload: InclusionToggleRequest,
    session: SessionDep,
) -> InclusionToggleResponse:
    try:
        result = await toggle_element_inclusion(
            session,
            document_id=document_id,
            page_no=page_number,
            element_index=element_index,
            include_in_chunks=payload.include_in_chunks,
            reason=payload.reason,
        )
    except OverrideError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return InclusionToggleResponse(
        element_index=element_index,
        self_ref=result["self_ref"],
        include_in_chunks=result["include_in_chunks"],
    )


@page_router.post(
    "/re-parse-region",
    response_model=ReparseRegionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def post_reparse_region(
    document_id: UUID,
    page_number: int,
    payload: ReparseRegionRequest,
    session: SessionDep,
) -> ReparseRegionResponse:
    """Enqueue a Celery task that re-processes a user-drawn region.

    The reviewer polls progress via GET /documents/{id}/tasks/{task_id}
    (defined in api/chunks.py — re-used here, single Celery state endpoint).
    """
    # bounded validation — degenerate bboxes get rejected before hitting the
    # worker (which would re-validate anyway, but a 400 is friendlier than a
    # task that fails minutes later).
    b = payload.bbox
    if b.r <= b.l or b.t <= b.b:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"invalid bbox: l={b.l} t={b.t} r={b.r} b={b.b}",
        )
    if payload.processing_mode not in ("auto", "ocr_only", "vlm_describe"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"invalid processing_mode: {payload.processing_mode}",
        )
    settings = get_settings()
    if payload.processing_mode == "vlm_describe" and not settings.vlm_enabled:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="VLM disabled — set VLM_ENABLED=true to use vlm_describe",
        )

    # Ensure the document/page exists before enqueueing.
    from sqlalchemy import select as _select
    from vetdoc.infrastructure.db.models import (
        DocumentORM as _Doc,
        ParsePageORM as _PP,
    )
    if await session.get(_Doc, document_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")
    if not await session.scalar(
        _select(_PP).where(_PP.document_id == document_id, _PP.page_number == page_number)
    ):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"parse_pages row not found for page {page_number}",
        )

    from vetdoc.workers.parsing_tasks import reparse_region as reparse_task
    task = reparse_task.delay(
        str(document_id),
        page_number,
        {"l": b.l, "t": b.t, "r": b.r, "b": b.b},
        payload.expected_type,
        payload.processing_mode,
        payload.replace_overlapping,
    )
    return ReparseRegionResponse(task_id=task.id, status="processing")


# ── POST /elements/{i}/re-parse — targeted, by element index ──────────────

class _ReparseElementBody(BaseModel):
    """Targeted re-parse of a specific element. Same payload as region
    re-parse minus the bbox (we read it from the element)."""
    expected_type: str
    processing_mode: str = "auto"


@router.post(
    "/{element_index}/re-parse",
    response_model=ReparseRegionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def post_reparse_element(
    document_id: UUID,
    page_number: int,
    element_index: int,
    payload: _ReparseElementBody,
    session: SessionDep,
) -> ReparseRegionResponse:
    """Re-parse a single existing element. Pulls its bbox from parsed.json
    and forwards to the region task with replace_overlapping=True so the
    targeted element is replaced exactly (1:1)."""
    if payload.processing_mode not in ("auto", "ocr_only", "vlm_describe"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"invalid processing_mode: {payload.processing_mode}",
        )
    settings = get_settings()
    if payload.processing_mode == "vlm_describe" and not settings.vlm_enabled:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="VLM disabled — set VLM_ENABLED=true to use vlm_describe",
        )

    # Resolve element by walking parsed.json the same way the right pane does.
    from vetdoc.application.override_element import OverrideError, _find_element, _load_parsed
    try:
        parsed = _load_parsed(document_id)
        item = _find_element(parsed, page_number, element_index)
    except OverrideError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    prov = (item.get("prov") or [{}])[0]
    bbox = prov.get("bbox") or {}
    if not all(k in bbox for k in ("l", "t", "r", "b")):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="element has no usable bbox to re-parse",
        )

    from vetdoc.workers.parsing_tasks import reparse_region as reparse_task
    task = reparse_task.delay(
        str(document_id),
        page_number,
        {"l": bbox["l"], "t": bbox["t"], "r": bbox["r"], "b": bbox["b"]},
        payload.expected_type,
        payload.processing_mode,
        True,  # replace_overlapping — always on for targeted re-parse
    )
    return ReparseRegionResponse(task_id=task.id, status="processing")


# ── Region hints (queued annotations, batched apply) ──────────────────────

async def _get_page(session, document_id: UUID, page_number: int) -> ParsePageORM:
    page = await session.scalar(
        select(ParsePageORM).where(
            ParsePageORM.document_id == document_id,
            ParsePageORM.page_number == page_number,
        )
    )
    if page is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"parse_pages not found for page {page_number}",
        )
    return page


@page_router.get("/region-hints", response_model=RegionHintsList)
async def list_region_hints(
    document_id: UUID, page_number: int, session: SessionDep,
) -> RegionHintsList:
    page = await _get_page(session, document_id, page_number)
    overrides = list(page.element_overrides or [])
    hints = all_region_hints(overrides)
    pending = [h for h in hints if not h.get("applied")]
    applied = [h for h in hints if h.get("applied")]
    return RegionHintsList(
        page_number=page_number,
        pending=[RegionHintRead(**h) for h in pending],
        applied=[RegionHintRead(**h) for h in applied],
        total=len(hints),
    )


@page_router.post(
    "/region-hints",
    response_model=AddHintAndApplyResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_region_hint(
    document_id: UUID,
    page_number: int,
    payload: RegionHintRequest,
    session: SessionDep,
) -> AddHintAndApplyResponse:
    """Add a region rule for this page AND immediately rebuild the page.

    Declarative model: the page state is `pristine_snapshot + apply(all_hints)`.
    Each new hint triggers a full replay so the result is deterministic.
    Returns 201 with the new hint record + a task_id the client polls.
    """
    b = payload.bbox
    if b.r <= b.l or b.t <= b.b:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"invalid bbox: l={b.l} t={b.t} r={b.r} b={b.b}",
        )
    if payload.processing_mode not in ("auto", "ocr_only", "vlm_describe"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"invalid processing_mode: {payload.processing_mode}",
        )
    settings = get_settings()
    if payload.processing_mode == "vlm_describe" and not settings.vlm_enabled:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="VLM disabled — set VLM_ENABLED=true to use vlm_describe",
        )

    page = await _get_page(session, document_id, page_number)

    hint = make_region_hint_record(
        hint_id=str(uuid4()),
        bbox={"l": b.l, "t": b.t, "r": b.r, "b": b.b},
        expected_type=payload.expected_type,
        processing_mode=payload.processing_mode,
        description=payload.description,
    )
    page.element_overrides = [*(page.element_overrides or []), hint]
    await session.flush()
    await session.commit()  # hint must be visible to the worker session

    from vetdoc.workers.parsing_tasks import apply_region_hints as task_fn
    task = task_fn.delay(str(document_id), page_number)
    return AddHintAndApplyResponse(
        hint=RegionHintRead(**hint),
        task_id=task.id,
        status="processing",
    )


@page_router.delete(
    "/region-hints/{hint_id}",
    response_model=DeleteHintAndApplyResponse,
)
async def delete_region_hint(
    document_id: UUID, page_number: int, hint_id: str, session: SessionDep,
) -> DeleteHintAndApplyResponse:
    """Remove a hint AND rebuild the page without it.

    Declarative: removing a rule has to roll back the changes it made.
    Cheapest path is replay from the pristine snapshot with the remaining
    hints — same code as add."""
    page = await _get_page(session, document_id, page_number)
    overrides = list(page.element_overrides or [])
    new_overrides = [
        o for o in overrides
        if not (
            o.get("override_type") == OverrideType.REGION_HINT.value
            and o.get("hint_id") == hint_id
        )
    ]
    if len(new_overrides) == len(overrides):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="hint not found")
    page.element_overrides = new_overrides
    await session.flush()
    await session.commit()

    from vetdoc.workers.parsing_tasks import apply_region_hints as task_fn
    task = task_fn.delay(str(document_id), page_number)
    return DeleteHintAndApplyResponse(
        deleted_hint_id=hint_id,
        task_id=task.id,
        status="processing",
    )


@page_router.post(
    "/apply-hints",
    response_model=ApplyHintsResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def apply_region_hints(
    document_id: UUID, page_number: int, session: SessionDep,
) -> ApplyHintsResponse:
    page = await _get_page(session, document_id, page_number)
    pending = pending_region_hints(list(page.element_overrides or []))
    if not pending:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="no pending region hints on this page",
        )

    from vetdoc.workers.parsing_tasks import apply_region_hints as task_fn
    task = task_fn.delay(str(document_id), page_number)
    return ApplyHintsResponse(
        task_id=task.id,
        pending_count=len(pending),
        status="processing",
    )


@page_router.post("/discard-overrides")
async def discard_page_overrides(
    document_id: UUID, page_number: int, session: SessionDep,
) -> dict:
    """Clear all reviewer overrides on this page (inclusion toggles, type
    overrides, region hints).

    Declarative: removing every hint replays the page from the pristine
    snapshot — apply_region_hints regenerates parsed.json cleanly.
    """
    page = await _get_page(session, document_id, page_number)
    overrides = list(page.element_overrides or [])
    region_hints_count = sum(
        1 for o in overrides
        if o.get("override_type") == OverrideType.REGION_HINT.value
    )
    page.element_overrides = []
    await session.flush()
    await session.commit()

    task_id: str | None = None
    if region_hints_count > 0:
        from vetdoc.workers.parsing_tasks import apply_region_hints as task_fn
        task = task_fn.delay(str(document_id), page_number)
        task_id = task.id

    return {
        "discarded": len(overrides),
        "region_hints_cleared": region_hints_count,
        "task_id": task_id,
    }
