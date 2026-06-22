"""VLM API — describe veterinary figures via AWS Bedrock.

Sync endpoints (each call is ~3-5s, well within HTTP budget):
  POST   /documents/{id}/pictures/{i}/describe       run VLM, store in parsed.json
  GET    /documents/{id}/pictures/{i}/description    read cached description
  GET    /documents/{id}/vlm-status                  per-document progress overview
  POST   /documents/{id}/describe-all-visuals        batch (sync inline loop)
  GET    /vlm/health                                  Bedrock connectivity check

Design choice: sync rather than Celery. Each call is small and independent;
introducing a polling round-trip on the frontend adds complexity with no UX
benefit. The Celery task `describe_visual_element` exists in workers/ for
future async batch use (e.g. Phase 2 "describe library").
"""

from __future__ import annotations

import logging
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from vetdoc.api.deps import SessionDep
from vetdoc.config import get_settings
from vetdoc.infrastructure.db.models import DocumentORM
from vetdoc.infrastructure.vlm.bedrock_client import (
    VLMClientError,
    VLMDisabledError,
    build_client_from_settings,
)
from vetdoc.infrastructure.vlm.image_crop import (
    CropError,
    crop_picture,
    find_picture,
    load_parsed_json,
    picture_classification,
)
from vetdoc.infrastructure.vlm.prompts import SYSTEM_PROMPT, get_prompt_for_kind
from vetdoc.schemas.vlm import (
    DescribeBatchRequest,
    DescribeBatchResponse,
    DescribeRequest,
    DescribeResponse,
    PictureSummary,
    VLMDescriptionRead,
    VLMHealthResponse,
    VLMStatusResponse,
)

logger = logging.getLogger(__name__)


# Two routers: one document-scoped (mirrors parse_review pattern), one global.
doc_router = APIRouter(prefix="/documents/{document_id}", tags=["vlm"])
global_router = APIRouter(prefix="/vlm", tags=["vlm"])


async def _ensure_document(session, document_id: UUID) -> DocumentORM:
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")
    return doc


def _save_parsed(processed_dir: str, document_id: UUID, parsed: dict) -> None:
    """Persist mutated parsed.json. Path containment guarded by image_crop loaders."""
    import json
    root = Path(processed_dir).resolve()
    target = (root / str(document_id) / "parsed.json").resolve()
    target.relative_to(root)  # raises if escape attempted
    target.write_text(
        json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8",
    )


# ── POST /pictures/{i}/describe ──────────────────────────────────────────

@doc_router.post(
    "/pictures/{picture_index}/describe",
    response_model=DescribeResponse,
)
async def describe_picture(
    document_id: UUID,
    picture_index: int,
    payload: DescribeRequest,
    session: SessionDep,
) -> DescribeResponse:
    await _ensure_document(session, document_id)
    settings = get_settings()

    if not settings.vlm_enabled:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="VLM is disabled. Set VLM_ENABLED=true and configure AWS credentials.",
        )

    try:
        parsed = load_parsed_json(settings.processed_dir, str(document_id))
        pic = find_picture(parsed, picture_index)
    except CropError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    # Per-doc call budget — counted from existing descriptions in parsed.json.
    described = sum(1 for p in parsed.get("pictures") or [] if p.get("vlm_description"))
    if described >= settings.vlm_max_requests_per_doc and not pic.get("vlm_description"):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"per-document VLM budget reached ({described} ≥ "
                f"{settings.vlm_max_requests_per_doc})"
            ),
        )

    classification = payload.kind or picture_classification(pic)
    prompt = get_prompt_for_kind(classification)

    try:
        crop = crop_picture(parsed, pic, settings.processed_dir, str(document_id))
    except CropError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    client = build_client_from_settings(settings)
    try:
        result = client.describe_image(crop, prompt, system_prompt=SYSTEM_PROMPT)
    except VLMDisabledError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except VLMClientError as exc:
        # Bedrock-side errors: access denied, throttled, validation, etc.
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    pic["vlm_description"] = {
        "text": result.description,
        "kind": classification,
        **{k: v for k, v in result.to_dict().items() if k != "description"},
    }
    _save_parsed(settings.processed_dir, document_id, parsed)

    page_no = (pic.get("prov") or [{}])[0].get("page_no", 0)
    return DescribeResponse(
        document_id=document_id,
        picture_index=picture_index,
        page_number=page_no,
        description=VLMDescriptionRead(**pic["vlm_description"]),
    )


# ── GET /pictures/{i}/description ─────────────────────────────────────────

@doc_router.get(
    "/pictures/{picture_index}/description",
    response_model=VLMDescriptionRead,
)
async def get_picture_description(
    document_id: UUID,
    picture_index: int,
    session: SessionDep,
) -> VLMDescriptionRead:
    await _ensure_document(session, document_id)
    settings = get_settings()

    try:
        parsed = load_parsed_json(settings.processed_dir, str(document_id))
        pic = find_picture(parsed, picture_index)
    except CropError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    vlm = pic.get("vlm_description")
    if not vlm:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=(
                f"picture {picture_index} not yet described — "
                f"POST /pictures/{picture_index}/describe first"
            ),
        )
    return VLMDescriptionRead(**vlm)


# ── GET /vlm-status ───────────────────────────────────────────────────────

@doc_router.get("/vlm-status", response_model=VLMStatusResponse)
async def vlm_status(document_id: UUID, session: SessionDep) -> VLMStatusResponse:
    await _ensure_document(session, document_id)
    settings = get_settings()

    try:
        parsed = load_parsed_json(settings.processed_dir, str(document_id))
    except CropError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    pics = parsed.get("pictures") or []
    summaries: list[PictureSummary] = []
    total_cost = 0.0
    described_count = 0

    for i, p in enumerate(pics):
        prov = (p.get("prov") or [{}])[0]
        vlm = p.get("vlm_description") or {}
        has_caption = bool(p.get("captions"))
        is_described = bool(vlm)
        if is_described:
            described_count += 1
            total_cost += float(vlm.get("cost_usd") or 0)
        summaries.append(PictureSummary(
            picture_index=i,
            page_number=prov.get("page_no", 0),
            classification=picture_classification(p),
            has_caption=has_caption,
            described=is_described,
            described_at_model=vlm.get("model_id"),
            cost_usd=vlm.get("cost_usd"),
        ))

    return VLMStatusResponse(
        document_id=document_id,
        vlm_enabled=settings.vlm_enabled,
        model_id=settings.vlm_model_id,
        total_pictures=len(pics),
        described=described_count,
        pending=len(pics) - described_count,
        total_cost_usd=round(total_cost, 6),
        pictures=summaries,
    )


# ── POST /describe-all-visuals ────────────────────────────────────────────

@doc_router.post("/describe-all-visuals", response_model=DescribeBatchResponse)
async def describe_all_visuals(
    document_id: UUID,
    payload: DescribeBatchRequest,
    session: SessionDep,
) -> DescribeBatchResponse:
    """Sync batch describe. ~3-5s per picture, so a 50-picture book is ~3 min.
    Acceptable for a one-time-per-book operation; if it becomes a UX issue we
    switch to Celery + polling.
    """
    await _ensure_document(session, document_id)
    settings = get_settings()

    if not settings.vlm_enabled:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="VLM is disabled. Set VLM_ENABLED=true and configure AWS credentials.",
        )

    try:
        parsed = load_parsed_json(settings.processed_dir, str(document_id))
    except CropError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    pics = parsed.get("pictures") or []
    wanted_classes = set(payload.classifications_filter or [])

    client = build_client_from_settings(settings)
    described = skipped = failed = 0
    total_cost = 0.0
    errors: list[str] = []

    for i, pic in enumerate(pics):
        if payload.skip_already_described and pic.get("vlm_description"):
            skipped += 1
            continue
        classification = picture_classification(pic)
        if wanted_classes and classification not in wanted_classes:
            skipped += 1
            continue
        if described >= settings.vlm_max_requests_per_doc:
            errors.append(
                f"budget reached at picture {i} (limit {settings.vlm_max_requests_per_doc})"
            )
            break

        try:
            crop = crop_picture(parsed, pic, settings.processed_dir, str(document_id))
            prompt = get_prompt_for_kind(classification)
            result = client.describe_image(crop, prompt, system_prompt=SYSTEM_PROMPT)
        except (CropError, VLMClientError, VLMDisabledError) as exc:
            failed += 1
            errors.append(f"picture {i}: {type(exc).__name__}: {exc}"[:200])
            continue

        pic["vlm_description"] = {
            "text": result.description,
            "kind": classification,
            **{k: v for k, v in result.to_dict().items() if k != "description"},
        }
        described += 1
        total_cost += result.cost_usd

    # One write at the end — avoid N writes during the batch.
    _save_parsed(settings.processed_dir, document_id, parsed)

    return DescribeBatchResponse(
        document_id=document_id,
        requested=len(pics),
        described=described,
        skipped=skipped,
        failed=failed,
        total_cost_usd=round(total_cost, 6),
        errors=errors,
    )


# ── GET /vlm/health ───────────────────────────────────────────────────────

@global_router.get("/health", response_model=VLMHealthResponse)
async def vlm_health() -> VLMHealthResponse:
    settings = get_settings()
    if not settings.vlm_enabled:
        return VLMHealthResponse(
            status="disabled",
            model_id=settings.vlm_model_id,
            region=settings.aws_region,
            detail="VLM_ENABLED=false. Set to true and configure AWS credentials.",
        )
    client = build_client_from_settings(settings)
    ok, detail = client.health_check()
    return VLMHealthResponse(
        status="healthy" if ok else "unavailable",
        model_id=settings.vlm_model_id,
        region=settings.aws_region,
        detail=detail,
    )
