"""Pydantic v2 DTOs for /api/documents."""

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field

from vetdoc.core.parse_health import is_parse_stuck


# Phase 4 Sprint 0 — closed 4-level authority enum (spec.md §FR-1, plan
# §4.1 AUTHORITY_LEVELS). Pydantic boundary mirrors the DB CHECK
# constraint so an unknown value gets a 422 from FastAPI instead of a
# 500 from psycopg's IntegrityError.
AuthorityLevel = Literal[
    "peer_reviewed",
    "guideline",
    "textbook",
    "clinic_internal",
]


class DocumentLanguage(StrEnum):
    EN = "en"
    UK = "uk"
    MIXED = "mixed"


class ProcessingStatus(StrEnum):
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


class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    filename: str
    language: DocumentLanguage
    status: ProcessingStatus
    error: str | None
    created_at: datetime
    updated_at: datetime

    # Phase 3 Sprint 0 — corpus lifecycle hooks (Phase 4 foundation).
    # Always nullable in API output; populated only if curator supplied
    # them on upload (see DocumentLifecycleUpdate). Spec ref:
    # specs/phase-3-graphrag-ragas/spec.md §FR-8.
    published_year: int | None = None
    edition: str | None = None
    authority_level: AuthorityLevel | None = None

    # Phase 4 Sprint 0 — supersedence link + publisher (spec.md §FR-1).
    # Both nullable; populated via PATCH /lifecycle.
    supersedes_doc_id: UUID | None = None
    publisher: str | None = None

    # Phase 4 refinement (Alembic 0013) — month-granular tiebreak.
    # Same-year publications (e.g. BSAVA 2024 March vs September issues)
    # need finer-grain ordering for the auto-resolver. Nullable; NULL
    # treated as 0 (older than any same-year-with-month publication).
    published_month: int | None = None

    # Phase 1 UX-polish §13 (FR-UX14) — PDF text-layer detection audit.
    # ``parse_ocr_used`` is the final decision passed to Docling
    # (False = text-PDF path; True = scan-PDF path or fallback).
    # ``parse_ocr_detection_reason`` is the human-readable explanation
    # surfaced in the DocumentDetail badge tooltip. Both NULL for docs
    # parsed before migration 0017 landed.
    parse_ocr_used: bool | None = None
    parse_ocr_detection_reason: str | None = None

    # Phase 1 UX-polish §12.5 (FR-UX18) — live parse progress heartbeat,
    # surfaced to the documents LIST view so curator sees current/total/
    # percent inline without opening each document detail.
    # NULL until first heartbeat fires (worker hasn't started page loop
    # yet) and for any pre-§12 documents. Shape:
    # {"current": int, "total": int, "percent": int, "updated_at": ISO}.
    parse_progress: dict | None = None

    # Phase 1 UX-polish §12.4 / AC-UX13.6 — stuck-parsing soft signal
    # surfaced to the documents LIST view (the detail page uses
    # /parse-progress for a definitive answer that includes Celery
    # inspect.active). Derived from status + updated_at via the shared
    # predicate so list-view and detail-view agree on the threshold.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_stuck(self) -> bool:
        return is_parse_stuck(self.status, self.updated_at)


class DocumentList(BaseModel):
    items: list[DocumentRead]
    total: int


class DocumentLifecycleUpdate(BaseModel):
    """Phase 3 Sprint 0 + Phase 4 Sprint 0 — lifecycle hook PATCH payload.

    All fields optional; PATCH semantics — unset field == no change.
    Explicit ``null`` in JSON clears the column. Phase 4 closes the
    open question Q-OPEN-1: ``authority_level`` is enforced at Pydantic
    boundary against the closed 4-level enum (mirrors DB CHECK).
    Year range 1900..2100 is a sanity guard, not a domain constraint.
    """

    model_config = ConfigDict(extra="forbid")

    published_year: int | None = None
    edition: str | None = None
    authority_level: AuthorityLevel | None = None

    # Phase 4 Sprint 0 — new fields.
    # supersedes_doc_id: existing-doc UUID this upload obsoletes. FK on
    #   the DB side; UUID validation here gives 422 on malformed input.
    # publisher: short organization name; max 128 mirrors DB column.
    supersedes_doc_id: UUID | None = None
    publisher: str | None = Field(default=None, max_length=128)

    # Phase 4 refinement (Alembic 0013) — month-granular tiebreak for
    # same-year publications. ge/le mirror DB CHECK constraint. Pydantic
    # boundary returns 422 on out-of-range; never reaches Postgres.
    published_month: int | None = Field(default=None, ge=1, le=12)
