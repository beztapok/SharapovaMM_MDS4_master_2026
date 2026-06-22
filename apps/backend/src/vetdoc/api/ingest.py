"""Push approved chunks to ChromaDB."""

from __future__ import annotations

import logging
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, select

from vetdoc.api.deps import SessionDep
from vetdoc.infrastructure.db.models import (
    ChunkORM,
    DocumentORM,
    IngestionRunORM,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents/{document_id}", tags=["ingest"])


class PushRequest(BaseModel):
    pass  # nothing now; reserved for re-push flags later


class PushAccepted(BaseModel):
    document_id: UUID
    task_id: str
    status: Literal["queued"]
    approved_chunks: int
    skipped_chunks: int


class IngestionRunRead(BaseModel):
    id: UUID
    chroma_collection: str
    chunks_pushed: int
    chunks_skipped: int
    status: str
    started_at: str
    finished_at: str | None


@router.post("/push-to-chroma", response_model=PushAccepted, status_code=status.HTTP_202_ACCEPTED)
async def push_to_chroma(document_id: UUID, session: SessionDep) -> PushAccepted:
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")

    # Status precondition: chunked (chunking complete) or validated.
    if doc.status not in ("chunked", "validated", "pushed"):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=(
                f"Push blocked: document status is '{doc.status}', expected "
                "'chunked' or 'validated'. Run chunking and validation first."
            ),
        )

    approved = await session.scalar(
        select(func.count())
        .select_from(ChunkORM)
        .where(
            ChunkORM.document_id == document_id,
            ChunkORM.validation_status == "approved",
        )
    ) or 0
    total = await session.scalar(
        select(func.count())
        .select_from(ChunkORM)
        .where(ChunkORM.document_id == document_id)
    ) or 0
    skipped = total - approved

    # Refusal precondition (plan §0.4.1) — also check upfront so the user gets
    # a clear "0 approved chunks" answer instead of a quiet pipeline.
    if approved == 0:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=(
                f"Push blocked: 0 chunks have validation_status='approved' "
                f"(out of {total}). Validate chunks before pushing."
            ),
        )

    # Move status to validated → pushed (worker flips to pushed at the end).
    if doc.status == "chunked":
        doc.status = "validated"
        await session.flush()

    from vetdoc.workers.embedding_tasks import embed_and_upsert
    task = embed_and_upsert.delay(str(document_id))

    return PushAccepted(
        document_id=document_id,
        task_id=task.id,
        status="queued",
        approved_chunks=approved,
        skipped_chunks=skipped,
    )


@router.get("/ingestion-runs", response_model=list[IngestionRunRead])
async def list_runs(document_id: UUID, session: SessionDep) -> list[IngestionRunRead]:
    rows = (
        await session.scalars(
            select(IngestionRunORM)
            .where(IngestionRunORM.document_id == document_id)
            .order_by(IngestionRunORM.started_at.desc())
        )
    ).all()
    return [
        IngestionRunRead(
            id=r.id,
            chroma_collection=r.chroma_collection,
            chunks_pushed=r.chunks_pushed,
            chunks_skipped=r.chunks_skipped,
            status=r.status,
            started_at=r.started_at.isoformat(),
            finished_at=r.finished_at.isoformat() if r.finished_at else None,
        )
        for r in rows
    ]
