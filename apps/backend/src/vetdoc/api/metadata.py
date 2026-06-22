"""Chunk metadata + validation API."""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from vetdoc.api.deps import SessionDep
from vetdoc.application.enrich_metadata import (
    EnrichmentError,
    apply_patch,
    normalize_patch,
)
from vetdoc.domain.taxonomy import (
    DRUG_CATEGORIES,
    RELATION_TYPES,
    VALID_SPECIES,
)
from vetdoc.infrastructure.db.models import (
    ChunkMetadataORM,
    ChunkORM,
    ValidationORM,
)
from vetdoc.schemas.chunk import (
    ChunkMetadataPatch,
    ChunkMetadataRead,
    ValidationCreate,
    ValidationRead,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["metadata"])


@router.patch(
    "/chunks/{chunk_id}/metadata",
    response_model=ChunkMetadataRead,
)
async def patch_chunk_metadata(
    chunk_id: UUID, payload: ChunkMetadataPatch, session: SessionDep
) -> ChunkMetadataRead:
    chunk = await session.scalar(
        select(ChunkORM)
        .where(ChunkORM.id == chunk_id)
        .options(selectinload(ChunkORM.chunk_metadata))
    )
    if chunk is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Chunk not found")

    try:
        normalized = normalize_patch(payload)
    except EnrichmentError as exc:
        # Plan invariant №2: reject unnormalized values up front. 422 = "well-
        # formed but semantically invalid".
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    md = chunk.chunk_metadata
    if md is None:
        md = ChunkMetadataORM(chunk_id=chunk.id)
        session.add(md)

    current = {
        "species": md.species,
        "topics": md.topics,
        "drugs": md.drugs,
        "conditions": md.conditions,
        "dosages": md.dosages,
        "relations": md.relations,
        "confidence": md.confidence,
    }
    merged = apply_patch(current, normalized)
    md.species = merged["species"]
    md.topics = merged["topics"]
    md.drugs = merged["drugs"]
    md.conditions = merged["conditions"]
    md.dosages = merged["dosages"]
    md.relations = merged["relations"]
    md.confidence = merged["confidence"]
    await session.flush()

    logger.info("metadata patched for chunk %s", chunk_id)
    return ChunkMetadataRead.model_validate(md)


@router.post(
    "/chunks/{chunk_id}/validate",
    response_model=ValidationRead,
    status_code=status.HTTP_201_CREATED,
)
async def validate_chunk(
    chunk_id: UUID, payload: ValidationCreate, session: SessionDep
) -> ValidationRead:
    chunk = await session.get(ChunkORM, chunk_id)
    if chunk is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Chunk not found")

    record = ValidationORM(
        chunk_id=chunk.id,
        kind=payload.kind.value,
        status=payload.status.value,
        note=payload.note,
        validated_by=payload.validated_by,
    )
    session.add(record)
    await session.flush()

    # Refresh denormalized cache on chunks.validation_status (plan §4.4 / §0.4.1).
    chunk.validation_status = _aggregate_status(chunk.validation_status, payload.status.value)
    await session.flush()

    return ValidationRead.model_validate(record)


def _aggregate_status(current: str, new: str) -> str:
    """Worst-status-wins aggregation: rejected/error sticks; otherwise promote.

    Conservative on purpose — once flagged, always flagged until cleared by an
    explicit re-validation flow (deferred to Phase 1.1).
    """
    order = ["pending", "needs_review", "approved", "rejected", "error"]
    if current in ("rejected", "error"):
        return current
    if new in ("rejected", "error"):
        return new
    return new if order.index(new) >= order.index(current) else current


# ── Bulk validation (UC5.1, 2026-05-24) ──────────────────────────────────
#
# Curator-facing convenience: validate every chunk of a document in one
# request. Primary use case is *testing / demo*: after Sprint changes
# (e.g. a chunker fix), reviewing 200 chunks one-by-one would mask the
# fix behind hours of manual clicking. The endpoint creates one
# ValidationORM row per chunk with the supplied (kind, status, note,
# validated_by) tuple and updates every chunk's denormalized
# validation_status via the same _aggregate_status worst-wins rule used
# by the per-chunk validate path. Returns per-chunk processed/skipped
# counters so the UI can surface "N approved, K already final" without
# refetching the full chunks list.
#
# Caveats:
#   - This route bypasses per-chunk note authoring (single note attached
#     to all rows). For production curation that's *not* what you want;
#     the per-chunk validate endpoint stays available.
#   - "skipped_final" chunks: rows where validation_status is already
#     rejected/error are NOT promoted (matches _aggregate_status policy).
#     They keep their existing verdict so a manually-rejected chunk
#     isn't silently overwritten by a batch run.


@router.post(
    "/documents/{document_id}/chunks/validate-all",
    response_model=dict,
    status_code=status.HTTP_200_OK,
)
async def bulk_validate_document_chunks(
    document_id: UUID,
    payload: ValidationCreate,
    session: SessionDep,
) -> dict:
    rows = (
        await session.execute(
            select(ChunkORM).where(ChunkORM.document_id == document_id),
        )
    ).scalars().all()

    if not rows:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail="No chunks found for this document",
        )

    processed = 0
    skipped_final = 0
    skipped_already = 0
    new_status = payload.status.value
    for chunk in rows:
        # _aggregate_status would also short-circuit, but be explicit so
        # we don't even create a stray validation row for already-final
        # chunks (rejected/error). Keeps the audit trail clean.
        if chunk.validation_status in ("rejected", "error"):
            skipped_final += 1
            continue
        # Bulk re-runs (the curator clicks "Validate all" twice) would
        # otherwise create N duplicate ValidationORM rows per re-run for
        # chunks already at the requested status. Skip the write entirely
        # when the chunk is already at the same status — the audit trail
        # already records the original verdict; nothing new to record.
        if chunk.validation_status == new_status:
            skipped_already += 1
            continue
        record = ValidationORM(
            chunk_id=chunk.id,
            kind=payload.kind.value,
            status=new_status,
            note=payload.note,
            validated_by=payload.validated_by,
        )
        session.add(record)
        chunk.validation_status = _aggregate_status(
            chunk.validation_status, new_status,
        )
        processed += 1

    await session.flush()
    logger.info(
        "bulk validate doc=%s: processed=%d, skipped_final=%d, skipped_already=%d, status=%s",
        document_id, processed, skipped_final, skipped_already, new_status,
    )
    return {
        "document_id": str(document_id),
        "processed": processed,
        "skipped_final": skipped_final,
        "skipped_already_at_status": skipped_already,
        "total": len(rows),
        "status": new_status,
        "kind": payload.kind.value,
    }


# ── Taxonomy lookup endpoint (frontend hits this for dropdowns) ──────────


@router.get("/taxonomy", tags=["taxonomy"])
async def get_taxonomy() -> dict:
    return {
        "species": VALID_SPECIES,
        "drug_categories": DRUG_CATEGORIES,
        "relation_types": RELATION_TYPES,
    }
