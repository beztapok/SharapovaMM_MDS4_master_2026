from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ContentType(StrEnum):
    TEXT = "text"
    TABLE = "table"
    IMAGE_CAPTION = "image_caption"
    PROTOCOL = "protocol"
    # Structured content (specs/phase-1-structured-content + migration 0006).
    # Master chunk + per-kind child variant.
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
    """Cached aggregate from `validations` table for fast Phase 2 retrieval filtering.

    Only chunks with status APPROVED are pushed to ChromaDB. This is the
    Refusal Mechanism precondition (plan §0.4.1, §4.4).
    """

    PENDING = "pending"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    ERROR = "error"


class Chunk(BaseModel):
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
    source_hash: str  # sha256 hex of text — for incremental re-indexing
    validation_status: ValidationStatus
    created_at: datetime
