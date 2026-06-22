"""API for structured-content curator edits.

Sprint 3 of specs/phase-1-structured-content.

  PATCH /chunks/{id}/structure
    Edit the JSON of a structured-content MASTER chunk. The endpoint
    revalidates against the kind-specific Pydantic schema (strict — per
    Q-SC4) and regenerates all children of the master from the new
    structure. Children are deleted-then-recreated rather than updated in
    place because their text is fully derived from the structure (paths
    for decision_tree, ordered steps for procedure, etc).
"""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from vetdoc.api.deps import SessionDep
from vetdoc.domain.structured_content import parse_structured_content
from vetdoc.infrastructure.chunking.structured_chunker import regenerate_children
from vetdoc.infrastructure.db.models import ChunkMetadataORM, ChunkORM

logger = logging.getLogger(__name__)
router = APIRouter(tags=["structured-content"])


class StructureUpdateRequest(BaseModel):
    """Replacement structure JSON. Must match the kind already on the chunk;
    the endpoint refuses kind changes (different chunking strategy)."""

    structure: dict


class StructureUpdateResponse(BaseModel):
    chunk_id: UUID
    kind: str
    children_regenerated: int


@router.patch(
    "/chunks/{chunk_id}/structure",
    response_model=StructureUpdateResponse,
)
async def patch_chunk_structure(
    chunk_id: UUID,
    payload: StructureUpdateRequest,
    session: SessionDep,
) -> StructureUpdateResponse:
    # Load master chunk + its metadata
    master = await session.scalar(
        select(ChunkORM)
        .where(ChunkORM.id == chunk_id)
        .options(selectinload(ChunkORM.chunk_metadata))
    )
    if master is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Chunk not found")
    md = master.chunk_metadata
    if md is None or md.structured_content_role != "master":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Only master chunks can have their structure edited",
        )

    # Strict-validate the new structure against the discriminated union
    try:
        parsed = parse_structured_content(payload.structure)
    except ValidationError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "Structure failed schema validation",
                "errors": exc.errors(),
            },
        ) from exc

    new_kind = parsed.kind
    if new_kind != md.structured_content_kind:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Cannot change kind from {md.structured_content_kind!r} to "
                f"{new_kind!r}; delete and re-process the picture instead."
            ),
        )

    sc_id = md.structured_content_id
    if sc_id is None:
        # Shouldn't happen for a master — but defend the data shape.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Master chunk missing structured_content_id (data corruption)",
        )

    # Delete existing children
    existing_children = (
        await session.scalars(
            select(ChunkORM)
            .join(ChunkMetadataORM, ChunkORM.id == ChunkMetadataORM.chunk_id)
            .where(ChunkMetadataORM.parent_chunk_id == master.id)
        )
    ).all()
    for child in existing_children:
        await session.delete(child)
    await session.flush()

    # Persist new structure on the master
    md.structure = payload.structure

    # Regenerate children using the same heading_path, page, bbox as master
    max_index = (
        await session.scalar(
            select(ChunkORM.index)
            .where(ChunkORM.document_id == master.document_id)
            .order_by(ChunkORM.index.desc())
        )
    ) or 0
    new_children = regenerate_children(
        structure=payload.structure,
        master_chunk_id=master.id,
        structured_content_id=sc_id,
        page_start=master.page_start,
        page_end=master.page_end,
        bbox=master.bbox,
        heading_path=list(master.heading_path or []),
        start_index=max_index + 1,
    )
    for child in new_children:
        orm_kwargs: dict = dict(
            document_id=master.document_id,
            index=child.index,
            text=child.text,
            content_type=child.content_type,
            page_start=child.page_start,
            page_end=child.page_end,
            bbox=child.bbox,
            heading_path=child.heading_path,
            source_hash=child.source_hash,
            validation_status="pending",
        )
        if child.id is not None:
            orm_kwargs["id"] = child.id
        new_row = ChunkORM(**orm_kwargs)
        new_row.chunk_metadata = ChunkMetadataORM(
            structured_content_id=child.structured_content_id,
            structured_content_kind=child.structured_content_kind,
            structured_content_role=child.structured_content_role,
            structured_content_index=child.structured_content_index,
            parent_chunk_id=child.parent_chunk_id,
            structure=None,
        )
        session.add(new_row)
    await session.flush()

    logger.info(
        "structure patched on master %s: %d old children → %d new",
        chunk_id, len(existing_children), len(new_children),
    )
    return StructureUpdateResponse(
        chunk_id=chunk_id,
        kind=new_kind,
        children_regenerated=len(new_children),
    )
