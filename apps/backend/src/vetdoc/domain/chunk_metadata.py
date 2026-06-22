"""Typed DTOs for chunk_metadata JSONB fields.

Plan invariant №2 (GraphRAG-readiness, §0.4): drugs/conditions/relations are
objects (not strings) so that Phase 3 can build the knowledge graph without
re-parsing the corpus. enrich_metadata use-case validates against these models
and returns 422 for raw strings or unknown enum values.

Structured content (specs/phase-1-structured-content): flowcharts / procedures
/ matrices / etc. produce master + child chunks linked through
`structured_content_id` and `parent_chunk_id`. All fields are nullable so
existing chunks remain backward compatible.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from vetdoc.domain.structured_content import (
    StructuredContentKind,
    StructuredContentRole,
)

DrugMentionedAs = Literal[
    "dosage", "contraindication", "indication", "interaction", "side_effect"
]
ConditionRole = Literal["indication", "differential", "complication", "symptom"]


class DrugMention(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name_en: str
    name_uk: str | None = None
    category: str  # validated against taxonomy.DRUG_CATEGORIES at API layer
    mentioned_as: DrugMentionedAs


class ConditionMention(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name_en: str
    name_uk: str | None = None
    icd_vet: str | None = None
    role: ConditionRole


class Dosage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    drug: str  # canonical en name
    species: str  # MUST be normalized via taxonomy.normalize_species
    dose_min: float = Field(ge=0)
    dose_max: float = Field(ge=0)
    unit: str  # e.g. "mg/kg"
    route: str  # e.g. "PO", "IV", "SC"
    frequency: str  # e.g. "q12h"
    duration: str | None = None
    notes: str | None = None


class Relation(BaseModel):
    """Future graph edge. Empty in Phase 1, filled by LLM in Phase 3 — but
    the format is fixed now so the same chunks are reused without re-parsing."""

    model_config = ConfigDict(extra="forbid")

    from_type: str  # e.g. "drug", "condition", "species"
    from_value: str
    relation: str  # validated against taxonomy.RELATION_TYPES at API layer
    to_type: str
    to_value: str
    context: str | None = None


class ChunkMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    species: list[str] = Field(default_factory=list)  # normalized species codes
    topics: list[str] = Field(default_factory=list)
    drugs: list[DrugMention] = Field(default_factory=list)
    conditions: list[ConditionMention] = Field(default_factory=list)
    dosages: list[Dosage] = Field(default_factory=list)
    relations: list[Relation] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)

    # Structured content (see specs/phase-1-structured-content). All nullable —
    # an existing chunk that knew nothing about structured content stays valid.
    # Populated by the chunker when an element carries a kind-specific schema.
    structured_content_id: UUID | None = None
    structured_content_kind: StructuredContentKind | None = None
    structured_content_role: StructuredContentRole | None = None
    # Position of a child inside its parent (step.index / outcome ordinal /
    # cell row offset / modifier ordinal / differential ordinal / effect ordinal).
    # `None` on master chunks and on legacy chunks.
    structured_content_index: int | None = None
    # Master → child link. None on masters and on legacy chunks.
    parent_chunk_id: UUID | None = None
    # Full JSON of the structured element, ONLY on master chunks. Children
    # carry just their atomic slice — the master is the source of truth so
    # the agent can walk the structure programmatically without re-querying.
    structure: dict | None = None
