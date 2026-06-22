from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ProcessingStatus(StrEnum):
    """Document state machine. Transitions are guarded by application use-cases.

    pending → parsing → parsed → parse_reviewing → parse_approved → chunking
    → chunked → validated → pushed
    (failed is reachable from any state via worker exceptions)

    The PARSE_APPROVED state is the Parse QA Gate (plan §0.4, §5).
    No chunking until this state; enforced both in UI and in API handler.
    """

    PENDING = "pending"
    PARSING = "parsing"
    PARSED = "parsed"
    PARSE_REVIEWING = "parse_reviewing"
    PARSE_APPROVED = "parse_approved"
    CHUNKING = "chunking"
    CHUNKED = "chunked"
    VALIDATED = "validated"
    PUSHED = "pushed"
    FAILED = "failed"


class DocumentLanguage(StrEnum):
    EN = "en"
    UK = "uk"
    MIXED = "mixed"


class Document(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    filename: str
    original_path: str
    processed_path: str | None
    language: DocumentLanguage
    status: ProcessingStatus
    error: str | None = None
    created_at: datetime
    updated_at: datetime

    # ── Phase 3 Sprint 0: corpus lifecycle hooks (Phase 4 foundation) ────
    # All nullable, all opt-in at upload time. Phase 1/2 behavior does NOT
    # depend on these. Phase 3 graph builder copies values into edge
    # properties; Phase 4 builds full lifecycle logic (recency boost,
    # supersedence, conflict detection) on top.
    # Spec ref: specs/phase-3-graphrag-ragas/spec.md §FR-8.
    published_year: int | None = None
    # Phase 4 refinement (Alembic 0013) — month-granular tiebreak for
    # auto-resolver lex order (rank desc, year desc, month desc).
    published_month: int | None = None
    edition: str | None = None
    authority_level: str | None = None

    # ── Phase 4 Sprint 0: corpus lifecycle v2 — supersedence + publisher ──
    # CHECK constraint at DB level enforces authority_level ∈
    # {peer_reviewed, guideline, textbook, clinic_internal} | NULL.
    # Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-1.
    supersedes_doc_id: UUID | None = None
    publisher: str | None = None
