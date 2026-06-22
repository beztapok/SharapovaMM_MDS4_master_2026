"""Chunks API. Hybrid sync/async chunking with Parse QA Gate enforcement."""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from vetdoc.api.deps import SessionDep
from vetdoc.application.chunk_document import (
    get_existing_chunks,
    perform_chunking,
)
from vetdoc.config import get_settings
from vetdoc.infrastructure.db.models import (
    ChunkMetadataORM,
    ChunkORM,
    DocumentORM,
    ParsePageORM,
)
from vetdoc.schemas.chunk import (
    ChunkAsync,
    ChunkMetadataRead,
    ChunkRead,
    ChunksList,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents/{document_id}", tags=["chunks"])


@router.get("/chunks", response_model=ChunksList)
async def list_chunks(document_id: UUID, session: SessionDep) -> ChunksList:
    rows = (
        await session.scalars(
            select(ChunkORM)
            .where(ChunkORM.document_id == document_id)
            .options(selectinload(ChunkORM.chunk_metadata))
            .order_by(ChunkORM.index)
        )
    ).all()

    return ChunksList(
        chunks=[_to_read(row) for row in rows],
        total=len(rows),
    )


@router.post("/chunks", status_code=status.HTTP_200_OK)
async def create_chunks(document_id: UUID, session: SessionDep):
    """Run chunking. Sync if document is small, async via Celery otherwise.

    Plan §0.4 + §5: gate-check enforces validation_status='parse_approved'.
    Even if the UI hides the button, an API caller must be rejected too.
    """
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")

    # GATE — second line of defence (UI is the first).
    if doc.status != "parse_approved":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=(
                f"Chunking blocked: document status is '{doc.status}', "
                "expected 'parse_approved'. Complete Parse QA first."
            ),
        )

    return await _run_chunking(session, doc)


# Statuses from which re-chunking is safe (no operation in progress and
# the document has reached or moved past `chunked`). Re-chunking from
# `pushed` is allowed but ChromaDB will diverge until the next push —
# the frontend warns the user about that.
_RE_CHUNK_FROM = frozenset({"chunked", "validated", "pushed", "failed"})


@router.post("/re-chunk", status_code=status.HTTP_200_OK)
async def rechunk(document_id: UUID, session: SessionDep):
    """Re-run chunking on a document that was already chunked.

    Use case: chunker or content-classifier code changed (e.g. table-footnote
    unfold), or the reviewer toggled element overrides after chunking, and
    the existing chunks need to be regenerated. Wipes all existing chunks
    and their validations (FK cascade) — Push to Chroma should be re-run
    afterwards if the document was already pushed.
    """
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")

    if doc.status not in _RE_CHUNK_FROM:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=(
                f"Re-chunking not allowed from status '{doc.status}'. "
                f"Allowed: {sorted(_RE_CHUNK_FROM)}. If status is 'chunking' "
                "or 'parsing', wait for the current operation to finish."
            ),
        )

    # Roll status back to parse_approved so the chunking pipeline accepts
    # the document. Same code path as create_chunks from here on.
    doc.status = "parse_approved"
    await session.flush()

    return await _run_chunking(session, doc)


async def _run_chunking(session, doc: DocumentORM):
    """Shared body for create_chunks and rechunk.

    Decides sync vs async by parsed page count and dispatches accordingly.
    Returns either a ChunksList (sync) or a JSONResponse with 202 (async).
    """
    settings = get_settings()
    document_id = doc.id

    page_count = await session.scalar(
        select(ParsePageORM.page_number)
        .where(ParsePageORM.document_id == document_id)
        .order_by(ParsePageORM.page_number.desc())
        .limit(1)
    ) or 0

    if page_count <= settings.chunking_sync_page_threshold:
        # Sync path
        doc.status = "chunking"
        await session.flush()

        chunks = await perform_chunking(session, document_id)
        # perform_chunking sets status to "chunked" already.

        rows_full = (
            await session.scalars(
                select(ChunkORM)
                .where(ChunkORM.document_id == document_id)
                .options(selectinload(ChunkORM.chunk_metadata))
                .order_by(ChunkORM.index)
            )
        ).all()
        return ChunksList(
            chunks=[_to_read(r) for r in rows_full],
            total=len(chunks),
        )

    # Async path
    from vetdoc.workers.parsing_tasks import chunk_document as chunk_task

    doc.status = "chunking"
    await session.flush()
    task = chunk_task.delay(str(document_id))
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=ChunkAsync(
            document_id=document_id,
            task_id=task.id,
            status="queued",
            page_count=page_count,
        ).model_dump(mode="json"),
    )


def _to_read(row: ChunkORM) -> ChunkRead:
    md = row.chunk_metadata
    return ChunkRead(
        id=row.id,
        document_id=row.document_id,
        index=row.index,
        text=row.text,
        content_type=row.content_type,
        page_start=row.page_start,
        page_end=row.page_end,
        bbox=row.bbox,
        heading_path=row.heading_path,
        source_hash=row.source_hash,
        validation_status=row.validation_status,
        created_at=row.created_at,
        metadata=ChunkMetadataRead.model_validate(md) if md else None,
    )


# Convenience: Celery progress / state endpoint for async chunking polling.
# Reused by parse_pdf as well — the UI hits this with task_id from the
# original 202 response.
@router.get("/tasks/{task_id}", tags=["tasks"])
async def get_task_state(document_id: UUID, task_id: str, session: SessionDep):
    """Lightweight Celery state inspection. Avoids exposing raw broker state."""
    from celery.result import AsyncResult

    from vetdoc.workers.celery_app import app as celery_app

    res = AsyncResult(task_id, app=celery_app)
    state = res.state
    info = res.info if isinstance(res.info, (dict, list, str, int, float, type(None))) else None
    return {
        "document_id": str(document_id),
        "task_id": task_id,
        "state": state,
        "ready": res.ready(),
        "info": info,
    }
