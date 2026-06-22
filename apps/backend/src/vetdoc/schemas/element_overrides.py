"""Pydantic v2 DTOs for element override / inclusion / re-parse endpoints."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from vetdoc.domain.element_override import DoclingLabel


class TypeOverrideRequest(BaseModel):
    """PATCH /pages/{n}/elements/{i}/type body."""

    new_label: DoclingLabel
    reason: str = ""
    create_correction_rule: bool = False
    rule_description: str | None = None


class TypeOverrideResponse(BaseModel):
    element_index: int
    self_ref: str | None
    old_label: str
    new_label: str
    rule_id: UUID | None = None
    rule_created: bool


class InclusionToggleRequest(BaseModel):
    """PATCH /pages/{n}/elements/{i}/inclusion body."""

    include_in_chunks: bool
    reason: str = ""


class InclusionToggleResponse(BaseModel):
    element_index: int
    self_ref: str | None
    include_in_chunks: bool
    override: bool = True


class BBox(BaseModel):
    l: float
    t: float
    r: float
    b: float


class ReparseRegionRequest(BaseModel):
    """POST /pages/{n}/re-parse-region body."""

    bbox: BBox
    expected_type: str = Field(
        ...,
        description="What the reviewer thinks is in this region — used to pick "
                    "the right prompt / processor. Examples: table, paragraph, "
                    "flowchart, chart, picture, section_header.",
    )
    processing_mode: str = Field(
        default="auto",
        description="auto | ocr_only | vlm_describe",
    )
    replace_overlapping: bool = Field(
        default=True,
        description="If True (default), existing elements whose bbox overlaps "
                    "the new region >50% get auto-suppressed "
                    "(reviewer_include_in_chunks=False). Matches the typical "
                    "reviewer intent of replacing a bad recognition. Set False "
                    "to append the new element alongside the old ones.",
    )


class ReparseRegionResponse(BaseModel):
    """Accepted-style response with a task_id the client polls via /tasks/{id}."""

    task_id: str
    status: str = "processing"


class RegionHintRequest(BaseModel):
    """POST /pages/{n}/region-hints body."""

    bbox: BBox
    expected_type: str
    processing_mode: str = "auto"
    description: str = Field(
        default="",
        description="Free-text reviewer note (e.g. 'TOC of figures was split "
                    "into separate paragraphs by Docling').",
    )


class RegionHintRead(BaseModel):
    """One queued or applied hint."""

    hint_id: str
    bbox: BBox
    expected_type: str
    processing_mode: str
    description: str = ""
    applied: bool
    applied_at: str | None = None
    result_self_ref: str | None = None
    suppressed_count: int | None = None
    error: str | None = None
    created_at: str


class AddHintAndApplyResponse(BaseModel):
    """201 — hint persisted + apply task enqueued. Client polls task_id."""

    hint: RegionHintRead
    task_id: str
    status: str = "processing"


class DeleteHintAndApplyResponse(BaseModel):
    """200 — hint removed + page rebuild enqueued."""

    deleted_hint_id: str
    task_id: str
    status: str = "processing"


class RegionHintsList(BaseModel):
    page_number: int
    pending: list[RegionHintRead]
    applied: list[RegionHintRead]
    total: int


class ApplyHintsResponse(BaseModel):
    """202 — POST /pages/{n}/apply-hints; client polls task_id."""

    task_id: str
    pending_count: int
    status: str = "processing"


class ElementOverrideRecord(BaseModel):
    """One entry from parse_pages.element_overrides JSONB array."""

    element_index: int
    self_ref: str | None = None
    override_type: str
    old_value: str | None = None
    new_value: str | None = None
    include_in_chunks: bool | None = None
    reason: str = ""
    rule_id: UUID | None = None
    reparse_result: dict[str, Any] | None = None
    created_at: datetime
