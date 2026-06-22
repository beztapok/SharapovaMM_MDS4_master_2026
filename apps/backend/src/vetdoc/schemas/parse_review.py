"""Pydantic v2 DTOs for Parse Review API (plan §5.5)."""

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ParsePageStatus(StrEnum):
    PENDING = "pending"
    OK = "ok"
    WARNING = "warning"
    ERROR = "error"
    APPROVED = "approved"
    REJECTED = "rejected"


class ParsePageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    page_number: int
    status: ParsePageStatus
    ocr_used: bool
    ocr_confidence: float | None
    text_length: int
    elements_count: dict
    warnings: list[str]
    reviewer_note: str | None
    reviewed_at: datetime | None
    # Latest created_at across element_overrides[] — lets the UI tell
    # "unsaved" overrides (created after reviewed_at) from already-confirmed
    # ones. Null when the page has no overrides.
    last_override_at: datetime | None = None


class ParsePagesList(BaseModel):
    pages: list[ParsePageRead]
    total: int
    pages_by_status: dict[str, int]


class ParsedPageContent(BaseModel):
    """Returned by GET /pages/{n}/parsed — markdown + element list for the
    side-by-side review. element bbox is included for the (future) overlay."""

    page_number: int
    markdown: str
    elements: list[dict]
    ocr_used: bool
    ocr_confidence: float | None
    text_length: int
    # PDF page dimensions in points (BOTTOMLEFT origin matches Docling bboxes).
    # Used by the RegionSelector to convert canvas pixels to PDF coordinates.
    page_width_pt: float | None = None
    page_height_pt: float | None = None


class PageReviewRequest(BaseModel):
    status: Literal["approved", "rejected", "warning"]
    reviewer_note: str | None = None


class PageReviewResponse(BaseModel):
    page_number: int
    status: ParsePageStatus
    reviewed_at: datetime


class ParseReportGate(BaseModel):
    can_approve: bool
    reason: str | None = None
    blocking_pages: list[int] = Field(default_factory=list)
    rejected_pages: list[int] = Field(default_factory=list)


class ParseReportRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: UUID
    total_pages: int
    pages_ok: int
    pages_warning: int
    pages_error: int
    pages_reviewed: int
    pages_approved: int
    pages_rejected: int
    checks: dict
    elements_summary: dict
    gate: ParseReportGate


class ApproveParsingResponse(BaseModel):
    document_id: UUID
    status: str
    approved_at: datetime


class GateConflict(BaseModel):
    """Returned with status 409 when gate invariants are not satisfied."""

    detail: str
    blocking_pages: list[int] = Field(default_factory=list)
    rejected_pages: list[int] = Field(default_factory=list)
