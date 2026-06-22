"""Pydantic v2 DTOs for the VLM API."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DescribeRequest(BaseModel):
    """POST /pictures/{i}/describe body."""

    kind: str | None = Field(
        default=None,
        description="Override the auto-detected picture kind. One of: "
                    "flowchart, chart, microscopy, microbiology, clinical_photo, "
                    "histology, table_image, default. Or a raw Docling label "
                    "(flow_chart, bar_chart, photograph, ...).",
    )


class VLMDescriptionRead(BaseModel):
    """Cached VLM description stored on parsed.json[pictures][i].vlm_description."""

    text: str
    kind: str | None = None
    model_id: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    stop_reason: str
    latency_seconds: float
    cost_usd: float


class DescribeResponse(BaseModel):
    """POST /pictures/{i}/describe synchronous response."""

    document_id: UUID
    picture_index: int
    page_number: int
    description: VLMDescriptionRead


class PictureSummary(BaseModel):
    """One picture in /vlm-status listing."""

    picture_index: int
    page_number: int
    classification: str | None
    has_caption: bool
    described: bool
    described_at_model: str | None = None
    cost_usd: float | None = None


class VLMStatusResponse(BaseModel):
    """GET /vlm-status — describes-progress overview for one document."""

    document_id: UUID
    vlm_enabled: bool
    model_id: str
    total_pictures: int
    described: int
    pending: int
    total_cost_usd: float
    pictures: list[PictureSummary]


class VLMHealthResponse(BaseModel):
    """GET /vlm/health — Bedrock connectivity check."""

    status: Literal["healthy", "disabled", "unavailable"]
    model_id: str
    region: str
    detail: str


class DescribeBatchRequest(BaseModel):
    """POST /describe-all-visuals body."""

    skip_already_described: bool = True
    classifications_filter: list[str] | None = None


class DescribeBatchResponse(BaseModel):
    """Synchronous response — sync mode runs the loop inline since each call
    is ~3s; for a typical book (~50 pictures) total ~150s acceptable for MVP."""

    document_id: UUID
    requested: int
    described: int
    skipped: int
    failed: int
    total_cost_usd: float
    errors: list[str] = Field(default_factory=list)
