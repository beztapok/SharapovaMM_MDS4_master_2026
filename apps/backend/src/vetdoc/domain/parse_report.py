from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ParseReport(BaseModel):
    """Aggregate snapshot of parse-time auto-QA. Frozen after creation;
    manual page reviews do not mutate this — they update parse_pages instead."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    total_pages: int
    pages_ok: int
    pages_warning: int
    pages_error: int
    checks: dict
    elements_summary: dict
    can_approve: bool
    blocking_errors: int
    created_at: datetime
