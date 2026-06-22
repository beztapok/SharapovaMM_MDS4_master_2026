"""Celery embedding queue. Phase 1 plan §5 / §0.4.1.

embed_and_upsert is the GATE for the Refusal Mechanism precondition: only
chunks with validation_status='approved' enter ChromaDB. Anything else is
counted as skipped and reported in the IngestionRun row so the UI shows
"K pushed, M skipped" honestly.
"""

from __future__ import annotations

import logging
import traceback
from datetime import datetime, timezone

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, selectinload

from vetdoc.config import get_settings
from vetdoc.infrastructure.chromadb_client import get_collection
from vetdoc.infrastructure.db.models import (
    ChunkORM,
    DocumentORM,
    IngestionRunORM,
)
from vetdoc.infrastructure.embedding.e5_encoder import embed_passages
from vetdoc.workers.celery_app import app

logger = logging.getLogger(__name__)


def _sync_session() -> Session:
    settings = get_settings()
    engine = create_engine(settings.database_url_sync, pool_pre_ping=True)
    return Session(bind=engine, expire_on_commit=False)


@app.task(
    bind=True, queue="embedding",
    name="vetdoc.workers.embedding_tasks.embed_and_upsert",
)
def embed_and_upsert(self, document_id: str) -> dict:
    """Embed approved chunks, upsert to ChromaDB.

    Refusal Mechanism precondition (plan §0.4.1):
        WHERE chunks.validation_status = 'approved'
    Everything else is skipped and counted, never silently embedded.
    """
    settings = get_settings()
    logger.info("embed_and_upsert: starting document_id=%s", document_id)

    with _sync_session() as session:
        doc = session.get(DocumentORM, document_id)
        if doc is None:
            logger.error("embed_and_upsert: document %s not found", document_id)
            return {"document_id": document_id, "status": "missing"}

        # Open an IngestionRun row so the UI can poll progress / final counts.
        run = IngestionRunORM(
            document_id=doc.id,
            chroma_collection=settings.chroma_collection,
            status="running",
        )
        session.add(run)
        session.commit()

        try:
            # Pull approved chunks + their metadata in one go.
            approved = (
                session.scalars(
                    select(ChunkORM)
                    .where(
                        ChunkORM.document_id == doc.id,
                        ChunkORM.validation_status == "approved",
                    )
                    .options(selectinload(ChunkORM.chunk_metadata))
                    .order_by(ChunkORM.index)
                )
            ).all()

            total_in_doc = (
                session.scalar(
                    select(__import__("sqlalchemy").func.count())
                    .select_from(ChunkORM)
                    .where(ChunkORM.document_id == doc.id)
                )
                or 0
            )

            skipped = total_in_doc - len(approved)
            logger.info(
                "embed_and_upsert: %d approved chunks (skipped %d)",
                len(approved), skipped,
            )

            # Idempotency / re-chunk safety: drop any existing vectors for this
            # document BEFORE upserting. Re-chunking wipes the Postgres chunks
            # and recreates them with fresh IDs, so a plain upsert (keyed by
            # chunk id) would leave the PREVIOUS push's vectors orphaned in
            # Chroma — two generations of vectors for one document, polluting
            # retrieval. Deleting by document_id first makes every push a clean
            # replace, and also clears vectors when a re-validated document now
            # has 0 approved chunks. (Discovered 2026-06-15: a re-chunked +
            # re-pushed document accumulated stale + current vectors.)
            collection = get_collection()
            collection.delete(where={"document_id": str(doc.id)})

            if not approved:
                run.chunks_pushed = 0
                run.chunks_skipped = skipped
                run.status = "done"
                run.finished_at = datetime.now(timezone.utc)
                if doc.status == "validated":
                    doc.status = "pushed"
                # Clear any stale error from a previous failed run — otherwise
                # the document detail page keeps showing the old traceback
                # even after status flips back to success.
                doc.error = None
                session.commit()
                return {
                    "document_id": document_id,
                    "status": "done",
                    "chunks_pushed": 0,
                    "chunks_skipped": skipped,
                }

            # Embed in batches via the singleton encoder.
            texts = [c.text for c in approved]
            vectors = embed_passages(texts)

            # Build payload — ALL fields needed for Phase 2 retrieval filters
            # live here so the agent can refuse without JOINing back to Postgres.
            ids = [str(c.id) for c in approved]
            metadatas = [_chunk_payload(c, doc) for c in approved]

            collection.upsert(
                ids=ids,
                embeddings=vectors,
                documents=texts,
                metadatas=metadatas,
            )

            run.chunks_pushed = len(approved)
            run.chunks_skipped = skipped
            run.status = "done"
            run.finished_at = datetime.now(timezone.utc)

            # Status flow: validated → pushed. Clear any stale error from a
            # prior failed run — otherwise the document detail page keeps
            # showing the old traceback even after this success.
            doc.status = "pushed"
            doc.error = None
            session.commit()

            logger.info(
                "embed_and_upsert: pushed %d, skipped %d to %s",
                len(approved), skipped, settings.chroma_collection,
            )
            return {
                "document_id": document_id,
                "status": "done",
                "chunks_pushed": len(approved),
                "chunks_skipped": skipped,
                "collection": settings.chroma_collection,
            }

        except Exception as exc:
            logger.exception("embed_and_upsert failed for %s", document_id)
            session.rollback()
            run2 = session.get(IngestionRunORM, run.id)
            doc2 = session.get(DocumentORM, document_id)
            if run2 is not None:
                run2.status = "failed"
                run2.finished_at = datetime.now(timezone.utc)
            if doc2 is not None:
                doc2.error = (
                    f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[:2000]}"
                )
            session.commit()
            raise


def _chunk_payload(chunk: ChunkORM, doc: DocumentORM) -> dict:
    """Flatten chunk + metadata into a Chroma-friendly dict.

    Chroma metadata only accepts scalar/string values per key, so list-typed
    fields are joined with commas — the agent can split if it needs lists.
    """
    md = chunk.chunk_metadata
    species_csv = ",".join(md.species) if md and md.species else ""
    topics_csv = ",".join(md.topics) if md and md.topics else ""
    heading_csv = " > ".join(chunk.heading_path) if chunk.heading_path else ""

    return {
        "document_id": str(doc.id),
        "document_title": doc.title,
        "language": str(doc.language),
        "page_start": int(chunk.page_start),
        "page_end": int(chunk.page_end),
        "content_type": str(chunk.content_type),
        "validation_status": str(chunk.validation_status),
        "confidence": float(md.confidence) if md else 0.0,
        "species_csv": species_csv,
        "topics_csv": topics_csv,
        "heading_path": heading_csv,
        "source_hash": chunk.source_hash,
    }
