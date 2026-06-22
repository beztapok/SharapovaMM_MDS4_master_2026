"""Documents API. Phase 1 minimal: upload, list, detail, delete."""

import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from sqlalchemy import func, select

from vetdoc.api.deps import SessionDep
from vetdoc.config import get_settings
from vetdoc.core.parse_health import STALE_PARSE_MINUTES, is_parse_stuck
from vetdoc.infrastructure.db.models import DocumentORM
from vetdoc.schemas.document import (
    DocumentLanguage,
    DocumentLifecycleUpdate,
    DocumentList,
    DocumentRead,
)
from vetdoc.schemas.parse_progress import (
    ParseProgressResponse,
    ReconcileResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents", tags=["documents"])

# OWASP A03/A04 — validate the actual byte content, not just the extension.
# All real PDFs start with %PDF- per ISO 32000-2 §7.5.2.
PDF_MAGIC = b"%PDF-"


@router.get("", response_model=DocumentList)
async def list_documents(session: SessionDep) -> DocumentList:
    result = await session.execute(
        select(DocumentORM).order_by(DocumentORM.created_at.desc())
    )
    docs = result.scalars().all()
    total = await session.scalar(select(func.count()).select_from(DocumentORM)) or 0
    return DocumentList(
        items=[DocumentRead.model_validate(d) for d in docs],
        total=total,
    )


@router.get("/{document_id}", response_model=DocumentRead)
async def get_document(document_id: UUID, session: SessionDep) -> DocumentRead:
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return DocumentRead.model_validate(doc)


@router.post("", response_model=DocumentRead, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    session: SessionDep,
    file: UploadFile = File(...),
    title: str = Form(..., min_length=1, max_length=512),
    language: DocumentLanguage = Form(DocumentLanguage.MIXED),
    # Phase 3 Sprint 0 — corpus lifecycle hooks (Phase 4 foundation).
    # All optional. Phase 1/2 pipeline behavior unchanged when omitted.
    # Spec ref: specs/phase-3-graphrag-ragas/spec.md §FR-8.
    published_year: int | None = Form(default=None, ge=1900, le=2100),
    edition: str | None = Form(default=None, max_length=64),
    authority_level: str | None = Form(default=None, max_length=32),
) -> DocumentRead:
    settings = get_settings()

    # OWASP A03 — extension is necessary but not sufficient.
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only PDF files are accepted",
        )

    # OWASP A04 — bound the read so an attacker can't fill the disk with one POST.
    # We stream-read up to max_upload_bytes + 1 to detect overflow and reject
    # before persisting anything to disk.
    chunks: list[bytes] = []
    total = 0
    chunk_size = 1024 * 1024  # 1 MB
    limit = settings.max_upload_bytes
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            logger.warning(
                "Upload rejected: size exceeded limit (filename=%s, limit=%d)",
                file.filename, limit,
            )
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File exceeds maximum size of {limit // (1024 * 1024)} MB",
            )
        chunks.append(chunk)

    contents = b"".join(chunks)

    # OWASP A03 — magic-byte check rejects renamed binaries and zip bombs
    # masquerading as PDFs.
    if not contents.startswith(PDF_MAGIC):
        logger.warning(
            "Upload rejected: PDF magic bytes missing (filename=%s, first8=%r)",
            file.filename, contents[:8],
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File content is not a valid PDF (missing %PDF- header)",
        )

    upload_dir = Path(settings.upload_dir).resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)

    doc_id = uuid4()
    # OWASP A03 path traversal — storage filename is UUID-only, never derived
    # from user-supplied filename. The original filename is stored separately
    # in DB column `filename` for display only.
    target_path = upload_dir / f"{doc_id}.pdf"
    target_path.write_bytes(contents)

    doc = DocumentORM(
        id=doc_id,
        title=title.strip(),
        filename=file.filename,
        original_path=str(target_path),
        language=language.value,
        status="pending",
        published_year=published_year,
        edition=edition.strip() if edition else None,
        authority_level=authority_level.strip() if authority_level else None,
    )
    session.add(doc)
    await session.flush()
    await session.refresh(doc)

    logger.info(
        "Document uploaded: id=%s title=%r size=%d language=%s",
        doc_id, doc.title, total, language.value,
    )

    # Enqueue parsing on the parsing queue. Worker impl in parsing_tasks.parse_pdf.
    # FR-UX12: store the Celery task id so the reconcile watchdog can later
    # verify whether the worker is still owning this task via
    # ``celery inspect active``.
    from vetdoc.workers.parsing_tasks import parse_pdf
    async_result = parse_pdf.delay(str(doc_id))
    doc.celery_task_id = async_result.id
    await session.flush()
    # Re-refresh after the second flush: ``documents.updated_at`` has
    # ``onupdate=func.now()`` so the just-flushed UPDATE invalidated its
    # cached value. Without an explicit refresh in async context, Pydantic's
    # ``DocumentRead.model_validate(doc)`` triggers a lazy SELECT that
    # raises ``MissingGreenlet`` outside the session greenlet (sqlalche.me/e/20/xd2s).
    await session.refresh(doc)

    return DocumentRead.model_validate(doc)


@router.patch("/{document_id}/lifecycle", response_model=DocumentRead)
async def update_document_lifecycle(
    document_id: UUID,
    payload: DocumentLifecycleUpdate,
    session: SessionDep,
) -> DocumentRead:
    """Phase 3 Sprint 0 + Phase 4 Sprint 0 — set/clear corpus lifecycle hooks.

    Used for retroactive backfill of `published_year`, `edition`,
    `authority_level`, plus the Phase 4 additions `supersedes_doc_id`
    and `publisher`. PATCH semantics: only fields explicitly present in
    JSON body are touched. Send ``null`` to clear a field. Phase 4
    enforces the closed 4-level authority enum at Pydantic boundary
    (spec.md §FR-1).

    `supersedes_doc_id` validation:
      - Must reference an existing document (404 if missing).
      - Must not equal the document being patched (no self-loop).
    """
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    data = payload.model_dump(exclude_unset=True)
    if "published_year" in data:
        doc.published_year = data["published_year"]
    if "edition" in data:
        doc.edition = data["edition"].strip() if data["edition"] else None
    if "authority_level" in data:
        doc.authority_level = data["authority_level"]  # already Literal-validated
    if "publisher" in data:
        doc.publisher = data["publisher"].strip() if data["publisher"] else None
    if "supersedes_doc_id" in data:
        new_id = data["supersedes_doc_id"]
        if new_id is not None:
            if new_id == document_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="A document cannot supersede itself",
                )
            target = await session.get(DocumentORM, new_id)
            if target is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"supersedes_doc_id {new_id} does not reference an existing document",
                )
        doc.supersedes_doc_id = new_id
    # Phase 4 refinement (Alembic 0013) — published_month: 1-12 already
    # Pydantic-validated; DB CHECK constraint is the defence-in-depth
    # net for raw-SQL bypass paths.
    if "published_month" in data:
        doc.published_month = data["published_month"]

    await session.flush()
    await session.refresh(doc)
    logger.info(
        "Document lifecycle updated: id=%s year=%s month=%s edition=%r "
        "authority=%r publisher=%r supersedes=%s",
        document_id, doc.published_year, doc.published_month, doc.edition,
        doc.authority_level, doc.publisher, doc.supersedes_doc_id,
    )
    return DocumentRead.model_validate(doc)


def _inspect_celery_active_task_ids() -> set[str]:
    """Return the set of Celery task IDs currently running across all
    parsing workers. Used by FR-UX13 reconcile to decide whether a
    `status='parsing'` document still has a live worker behind it.

    Failure modes (broker down, no workers responding) → return empty
    set. The reconcile endpoint treats "no active task seen" as
    permission to flip stale rows; a healthy parse still has a fresh
    heartbeat and won't be touched anyway (defence in depth via the
    30-min staleness check).
    """
    try:
        from vetdoc.workers.celery_app import app as celery_app
        inspector = celery_app.control.inspect(timeout=2.0)
        active = inspector.active() or {}
    except Exception as exc:  # noqa: BLE001 — defensive: broker outage
        logger.warning("celery inspect failed in reconcile: %s", exc)
        return set()
    task_ids: set[str] = set()
    for worker_tasks in active.values():
        for task in worker_tasks:
            tid = task.get("id")
            if tid:
                task_ids.add(tid)
    return task_ids


def _build_progress_snapshot(
    doc: DocumentORM, active_task_ids: set[str] | None = None,
) -> ParseProgressResponse:
    """Compose the FR-UX12 response shape from the DocumentORM state.

    Reads ``parse_progress`` JSONB + ``updated_at`` + ``celery_task_id``,
    derives ``seconds_since_heartbeat`` against the server clock, and
    flags ``is_stuck`` per the FR-UX13 rules.
    """
    progress = doc.parse_progress or {}
    current = progress.get("current")
    total = progress.get("total")
    percent = progress.get("percent")
    last_hb_str = progress.get("updated_at")

    last_hb: datetime | None = None
    if last_hb_str:
        try:
            last_hb = datetime.fromisoformat(last_hb_str.replace("Z", "+00:00"))
        except ValueError:
            last_hb = None

    # Fallback: when no parse_progress yet, fall back to documents.updated_at
    # so the frontend sees SOME baseline timestamp (sub-30-min upload won't
    # look stuck just because the heartbeat hasn't fired yet).
    seconds_since_hb: float | None = None
    if last_hb is not None:
        seconds_since_hb = (datetime.now(timezone.utc) - last_hb).total_seconds()
    elif doc.updated_at is not None:
        seconds_since_hb = (
            datetime.now(timezone.utc) - doc.updated_at.astimezone(timezone.utc)
        ).total_seconds()

    # is_stuck rule (FR-UX13):
    #   shared predicate (status='parsing' + heartbeat older than
    #   STALE_PARSE_MINUTES) — same source of truth as
    #   ``DocumentRead.is_stuck`` (used by list view, no inspect call).
    #   PLUS Celery inspect check when provided (definitive: detail
    #   view passes active_task_ids so we cross-check whether a worker
    #   actually owns this task right now).
    if last_hb is not None:
        soft_stuck = is_parse_stuck(doc.status, last_hb)
    elif doc.updated_at is not None:
        # Fall back to documents.updated_at when no heartbeat row yet
        # (worker died before first page).
        soft_stuck = is_parse_stuck(doc.status, doc.updated_at)
    else:
        soft_stuck = False

    is_stuck = False
    if soft_stuck:
        if active_task_ids is None or (
            doc.celery_task_id not in active_task_ids
        ):
            is_stuck = True

    return ParseProgressResponse(
        document_id=str(doc.id),
        status=doc.status,
        current=current,
        total=total,
        percent=percent,
        last_heartbeat_at=last_hb,
        seconds_since_heartbeat=seconds_since_hb,
        celery_task_id=doc.celery_task_id,
        celery_task_state=None,  # leave for a future enhancement; we drive
                                 # UX from heartbeat alone for now.
        is_stuck=is_stuck,
    )


@router.get(
    "/{document_id}/parse-progress",
    response_model=ParseProgressResponse,
)
async def get_parse_progress(
    document_id: UUID, session: SessionDep,
) -> ParseProgressResponse:
    """FR-UX12 — live progress snapshot polled by the frontend during
    ``status='parsing'``. Side-effect-free."""
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )
    # Calling inspect on every progress poll would be expensive AND
    # unnecessary — the staleness rule alone is enough to surface the
    # banner. We only inspect when the curator clicks reconcile (below).
    return _build_progress_snapshot(doc, active_task_ids=None)


@router.post(
    "/{document_id}/reconcile-parsing",
    response_model=ReconcileResponse,
)
async def reconcile_parsing(
    document_id: UUID, session: SessionDep,
) -> ReconcileResponse:
    """FR-UX13 — curator-triggered flip of a stuck `status='parsing'`
    row to ``status='failed'``.

    Guarded by three conditions (ALL must hold):
      1. Current status is exactly ``parsing``.
      2. Heartbeat is older than 30 min (or never written).
      3. Celery active inspect does NOT show our task id.

    On success: writes ``status='failed'`` + ``error="Parsing
    interrupted..."`` + clears ``celery_task_id``. Curator can then
    delete + re-upload or hit the existing Re-parse flow.

    Returns 409 when any guard fails (active task, fresh heartbeat,
    or already-terminal status).
    """
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )

    if doc.status != "parsing":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Document is not in 'parsing' state "
                f"(current status: {doc.status}). No reconcile needed."
            ),
        )

    active_task_ids = _inspect_celery_active_task_ids()
    snapshot = _build_progress_snapshot(doc, active_task_ids=active_task_ids)

    if not snapshot.is_stuck:
        secs = snapshot.seconds_since_heartbeat
        secs_repr = f"{secs:.0f}s" if secs is not None else "unknown"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Document does not appear stuck "
                f"(heartbeat {secs_repr} ago, task {'active' if doc.celery_task_id in active_task_ids else 'inactive'}). "
                f"Reconcile threshold is {STALE_PARSE_MINUTES} min."
            ),
        )

    previous_status = doc.status
    doc.status = "failed"
    doc.error = (
        "Parsing interrupted — worker died (likely OOM SIGKILL or restart). "
        "Reconcile triggered manually by curator. Delete + re-upload to retry."
    )
    doc.celery_task_id = None
    await session.flush()
    await session.commit()

    logger.warning(
        "reconcile-parsing: doc=%s flipped %s -> failed (heartbeat=%ss)",
        document_id, previous_status, snapshot.seconds_since_heartbeat,
    )

    return ReconcileResponse(
        document_id=str(doc.id),
        previous_status=previous_status,
        new_status="failed",
        reason=doc.error,
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: UUID, session: SessionDep) -> None:
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    # Best-effort cleanup of the PDF file (DB cascade handles the row + children).
    try:
        Path(doc.original_path).unlink(missing_ok=True)
    except OSError:
        pass

    await session.delete(doc)
