"""Pydantic v2 DTOs for /api/documents/{id}/chunks."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ContentType(StrEnum):
    TEXT = "text"
    TABLE = "table"
    IMAGE_CAPTION = "image_caption"
    PROTOCOL = "protocol"
    # Structured content (specs/phase-1-structured-content + migration 0006).
    STRUCTURED_DECISION_TREE_MASTER = "structured_decision_tree_master"
    STRUCTURED_DECISION_TREE_OUTCOME = "structured_decision_tree_outcome"
    STRUCTURED_PROCEDURE_MASTER = "structured_procedure_master"
    STRUCTURED_PROCEDURE_STEP = "structured_procedure_step"
    STRUCTURED_MATRIX_MASTER = "structured_matrix_master"
    STRUCTURED_MATRIX_CELL = "structured_matrix_cell"
    STRUCTURED_CONDITIONAL_DOSING_MASTER = "structured_conditional_dosing_master"
    STRUCTURED_DOSING_BASE = "structured_dosing_base"
    STRUCTURED_DOSING_MODIFIER = "structured_dosing_modifier"
    STRUCTURED_DIFFERENTIAL_MASTER = "structured_differential_master"
    STRUCTURED_DIFFERENTIAL_ITEM = "structured_differential_item"
    STRUCTURED_CORRELATION_MASTER = "structured_correlation_master"
    STRUCTURED_CORRELATION_EFFECT = "structured_correlation_effect"
    # life_cycle (migration 0007)
    STRUCTURED_LIFE_CYCLE_MASTER = "structured_life_cycle_master"
    STRUCTURED_LIFE_CYCLE_STAGE = "structured_life_cycle_stage"
    STRUCTURED_LIFE_CYCLE_TRANSITION = "structured_life_cycle_transition"
    STRUCTURED_LIFE_CYCLE_ZOONOTIC = "structured_life_cycle_zoonotic"
    # geographic_distribution (migration 0008)
    STRUCTURED_GEOGRAPHIC_DISTRIBUTION_MASTER = "structured_geographic_distribution_master"
    STRUCTURED_GEOGRAPHIC_DISTRIBUTION_VARIANT = "structured_geographic_distribution_variant"
    STRUCTURED_GEOGRAPHIC_DISTRIBUTION_AREA = "structured_geographic_distribution_area"


class ValidationStatus(StrEnum):
    PENDING = "pending"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    ERROR = "error"


# ── Metadata DTOs (graph-ready) ────────────────────────────────────────────

DrugMentionedAs = Literal[
    "dosage", "contraindication", "indication", "interaction", "side_effect"
]
ConditionRole = Literal["indication", "differential", "complication", "symptom"]


class DrugMention(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name_en: str
    name_uk: str | None = None
    category: str
    mentioned_as: DrugMentionedAs


class ConditionMention(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name_en: str
    name_uk: str | None = None
    icd_vet: str | None = None
    role: ConditionRole


class Dosage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    drug: str
    species: str
    dose_min: float = Field(ge=0)
    dose_max: float = Field(ge=0)
    unit: str
    route: str
    frequency: str
    duration: str | None = None
    notes: str | None = None


class Relation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_type: str
    from_value: str
    relation: str
    to_type: str
    to_value: str
    context: str | None = None


class ChunkMetadataRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    species: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    drugs: list[dict[str, Any]] = Field(default_factory=list)
    conditions: list[dict[str, Any]] = Field(default_factory=list)
    dosages: list[dict[str, Any]] = Field(default_factory=list)
    relations: list[dict[str, Any]] = Field(default_factory=list)
    confidence: float = 0.0
    # Structured content (specs/phase-1-structured-content). All nullable.
    structured_content_id: UUID | None = None
    structured_content_kind: str | None = None
    structured_content_role: str | None = None
    structured_content_index: int | None = None
    parent_chunk_id: UUID | None = None
    structure: dict | None = None


class ChunkMetadataPatch(BaseModel):
    """Partial update — only provided fields are written."""

    model_config = ConfigDict(extra="forbid")
    species: list[str] | None = None
    topics: list[str] | None = None
    drugs: list[DrugMention] | None = None
    conditions: list[ConditionMention] | None = None
    dosages: list[Dosage] | None = None
    relations: list[Relation] | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


# ── Chunk DTOs ─────────────────────────────────────────────────────────────


class ChunkRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    index: int
    text: str
    content_type: ContentType
    page_start: int
    page_end: int
    bbox: dict | None
    heading_path: list[str]
    source_hash: str
    validation_status: ValidationStatus
    created_at: datetime
    metadata: ChunkMetadataRead | None = None


class ChunksList(BaseModel):
    chunks: list[ChunkRead]
    total: int


class ChunkAsync(BaseModel):
    """202 response when chunking ran async."""

    document_id: UUID
    task_id: str
    status: Literal["queued"]
    page_count: int


# ── Validation ────────────────────────────────────────────────────────────


class ValidationKind(StrEnum):
    DOSAGE = "dosage"
    CONTRAINDICATION = "contraindication"
    GENERAL = "general"


class ValidationCreate(BaseModel):
    kind: ValidationKind
    status: ValidationStatus
    note: str | None = None
    validated_by: str | None = None


class ValidationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    chunk_id: UUID
    kind: ValidationKind
    status: ValidationStatus
    note: str | None
    validated_by: str | None
    validated_at: datetime
