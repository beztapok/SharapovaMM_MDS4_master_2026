from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ParsePageStatus(StrEnum):
    """Per-page QA status. Set automatically by worker-parsing, mutated by reviewer.

    pending  — page entry created, no checks yet (transient state)
    ok       — all auto-checks passed
    warning  — at least one auto-check returned WARNING
    error    — at least one auto-check returned ERROR (blocks Approve gate
               unless reviewer adds reviewer_note)
    approved — reviewer explicitly approved (overrides warning/error)
    rejected — reviewer marked page as unusable (blocks Approve gate
               unconditionally)
    """

    PENDING = "pending"
    OK = "ok"
    WARNING = "warning"
    ERROR = "error"
    APPROVED = "approved"
    REJECTED = "rejected"


class ParsePage(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    page_number: int
    status: ParsePageStatus
    ocr_used: bool
    ocr_confidence: float | None
    text_length: int
    elements_count: dict
    warnings: list[str]
    reviewer_note: str | None
    reviewed_at: datetime | None
    created_at: datetime
