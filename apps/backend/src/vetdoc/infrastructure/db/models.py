"""SQLAlchemy ORM models. Schema mirrors Alembic migrations 0001 + 0002."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# Reuse server-side ENUM types created by Alembic.
processing_status_t = ENUM(
    "pending", "parsing", "parsed", "parse_reviewing", "parse_approved",
    "chunking", "chunked", "validated", "pushed", "failed",
    name="processing_status", create_type=False,
)
document_language_t = ENUM("en", "uk", "mixed", name="document_language", create_type=False)
content_type_t = ENUM(
    "text", "table", "image_caption", "protocol",
    # Structured content kinds (migration 0006). Order must match the DB
    # enum so SQLAlchemy's local view stays in sync; new values can only be
    # appended (Postgres limitation).
    "structured_decision_tree_master", "structured_decision_tree_outcome",
    "structured_procedure_master", "structured_procedure_step",
    "structured_matrix_master", "structured_matrix_cell",
    "structured_conditional_dosing_master",
    "structured_dosing_base", "structured_dosing_modifier",
    "structured_differential_master", "structured_differential_item",
    "structured_correlation_master", "structured_correlation_effect",
    # life_cycle (migration 0007)
    "structured_life_cycle_master", "structured_life_cycle_stage",
    "structured_life_cycle_transition", "structured_life_cycle_zoonotic",
    # geographic_distribution (migration 0008)
    "structured_geographic_distribution_master",
    "structured_geographic_distribution_variant",
    "structured_geographic_distribution_area",
    name="content_type", create_type=False,
)
validation_status_t = ENUM(
    "pending", "needs_review", "approved", "rejected", "error",
    name="validation_status", create_type=False,
)
validation_kind_t = ENUM(
    "dosage", "contraindication", "general",
    name="validation_kind", create_type=False,
)
parse_page_status_t = ENUM(
    "pending", "ok", "warning", "error", "approved", "rejected",
    name="parse_page_status", create_type=False,
)


class DocumentORM(Base):
    __tablename__ = "documents"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    original_path: Mapped[str] = mapped_column(Text, nullable=False)
    processed_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str] = mapped_column(document_language_t, nullable=False)
    status: Mapped[str] = mapped_column(processing_status_t, nullable=False, default="pending")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    # Phase 3 Sprint 0 — corpus lifecycle hooks (Phase 4 foundation, opt-in).
    # See specs/phase-3-graphrag-ragas/spec.md §FR-8.
    published_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    edition: Mapped[str | None] = mapped_column(String(64), nullable=True)
    authority_level: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # Phase 4 Sprint 0 — corpus lifecycle v2: supersedence link + publisher.
    # See specs/phase-4-corpus-lifecycle/spec.md §FR-1.
    # CHECK constraint on authority_level ∈ {peer_reviewed, guideline,
    # textbook, clinic_internal} | NULL — enforced at DB layer by
    # migration 0010 (ck_documents_authority_level).
    supersedes_doc_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    publisher: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # Phase 4 refinement (Alembic 0013) — month-granular tiebreak for
    # auto-resolver lex order. CHECK constraint (1..12 | NULL) enforced
    # by migration 0013 (ck_documents_published_month).
    published_month: Mapped[int | None] = mapped_column(
        SmallInteger, nullable=True,
    )

    # Phase 1 UX-polish FR-UX12/13 — parse progress + stuck recovery
    # (migration 0016). ``celery_task_id`` is set right after parse_pdf
    # .delay() so a reconcile endpoint can later call ``celery inspect
    # active`` and decide whether the worker is still owning this task.
    # ``parse_progress`` is the JSONB heartbeat written every N pages
    # by parse_pdf — surfaced by ``GET /documents/{id}/parse-progress``.
    celery_task_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
    )
    parse_progress: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True,
    )

    # Phase 1 UX-polish §13 — PDF text-layer auto-detection audit
    # (migration 0017). FR-UX14: parse_pdf runs pypdf check before
    # Docling and either skips OCR for text-PDFs or applies OCR for
    # scan-PDFs. ``parse_ocr_used`` records the final decision and
    # ``parse_ocr_detection_reason`` carries the human-readable
    # explanation the curator sees in DocumentDetail badge tooltip.
    parse_ocr_used: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True,
    )
    parse_ocr_detection_reason: Mapped[str | None] = mapped_column(
        Text, nullable=True,
    )

    # Phase 5 LLM Curator — cost preview / gate / audit (migration 0014).
    # See specs/phase-5-llm-curator/spec.md §NFR-1 and §FR-8.
    # Pre-flight cost estimate is set BEFORE any Bedrock API call; the
    # gate in workers.llm_curator_tasks refuses to enqueue when estimate
    # exceeds the red-tier threshold ($10) without explicit force-run.
    llm_cost_estimate_usd: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    llm_cost_actual_usd: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    llm_skipped_reason: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
    )
    llm_forced_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    llm_passes_completed: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
    )

    chunks: Mapped[list["ChunkORM"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
    parse_pages: Mapped[list["ParsePageORM"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
    parse_report: Mapped["ParseReportORM | None"] = relationship(
        back_populates="document", cascade="all, delete-orphan", uselist=False
    )


class ChunkORM(Base):
    __tablename__ = "chunks"
    __table_args__ = (UniqueConstraint("document_id", "index", name="uq_chunks_document_index"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str] = mapped_column(content_type_t, nullable=False)
    page_start: Mapped[int] = mapped_column(Integer, nullable=False)
    page_end: Mapped[int] = mapped_column(Integer, nullable=False)
    bbox: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    heading_path: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    validation_status: Mapped[str] = mapped_column(
        validation_status_t, nullable=False, default="pending"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    # Phase 4 Sprint 0 — deprecation lifecycle (foundation for conflict
    # resolution in Sprint 3). Both nullable; default retrieval filters
    # `deprecated_at IS NULL` (Phase 2 retrieve extension in Sprint 3).
    # See specs/phase-4-corpus-lifecycle/spec.md §FR-1 / FR-7.
    deprecated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    superseded_by_chunk_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chunks.id", ondelete="SET NULL"),
        nullable=True,
    )

    document: Mapped["DocumentORM"] = relationship(back_populates="chunks")
    chunk_metadata: Mapped["ChunkMetadataORM | None"] = relationship(
        back_populates="chunk", cascade="all, delete-orphan", uselist=False
    )


class ChunkMetadataORM(Base):
    __tablename__ = "chunk_metadata"

    chunk_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chunks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    species: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    topics: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    drugs: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    conditions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    dosages: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    relations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    # Structured-content support (migration 0005). All nullable so existing
    # chunks remain valid. See specs/phase-1-structured-content/spec.md §FR-SC4.
    structured_content_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    structured_content_kind: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )
    structured_content_role: Mapped[str | None] = mapped_column(
        String(16), nullable=True
    )
    structured_content_index: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    parent_chunk_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    structure: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # Phase 5 FR-4 metadata seed from LLM curator. Curator reviews this
    # via MetadataEditor and commits the corrected version into the
    # canonical columns above (species, drugs, dosages, ...).
    # Migration 0015. INV-9: LLM never writes the canonical columns.
    llm_seed: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True,
    )

    chunk: Mapped["ChunkORM"] = relationship(back_populates="chunk_metadata")


class ParsePageORM(Base):
    __tablename__ = "parse_pages"
    __table_args__ = (
        UniqueConstraint("document_id", "page_number", name="uq_parse_pages_document_page"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(parse_page_status_t, nullable=False, default="pending")
    ocr_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ocr_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    text_length: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    elements_count: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    warnings: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    reviewer_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Per-page summary from content_classifier; full per-element roles live
    # in processed/{doc_id}/parsed.json.
    content_classification: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    # Reviewer corrections: type changes, inclusion toggles, region re-parses.
    # Shape documented in alembic 0004 + domain/element_override.py.
    element_overrides: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )

    # Phase 5 LLM Curator — per-page advice + page-isolated failure flag
    # (migration 0014). FR-2 group hints + FR-3 merge hints stored as
    # JSONB. ``llm_failed=True`` marks a page where the Bedrock call or
    # the Pydantic validation failed; the curator can clear the flag
    # manually to retry. See specs/phase-5-llm-curator/plan.md §1 A5.
    llm_group_hints: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True,
    )
    llm_merge_hints: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True,
    )
    llm_failed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    document: Mapped["DocumentORM"] = relationship(back_populates="parse_pages")


class CorrectionRuleORM(Base):
    __tablename__ = "correction_rules"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    source_document_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_page_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_element_index: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Matcher and action (see domain/correction_rule.py for typed shapes).
    condition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    action: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    description: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    times_applied: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class ValidationORM(Base):
    __tablename__ = "validations"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    chunk_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chunks.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(validation_kind_t, nullable=False)
    status: Mapped[str] = mapped_column(validation_status_t, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    validated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    validated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class IngestionRunORM(Base):
    __tablename__ = "ingestion_runs"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    chroma_collection: Mapped[str] = mapped_column(String(255), nullable=False)
    chunks_pushed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunks_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ParseReportORM(Base):
    __tablename__ = "parse_reports"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    total_pages: Mapped[int] = mapped_column(Integer, nullable=False)
    pages_ok: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pages_warning: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pages_error: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checks: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    elements_summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    can_approve: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    blocking_errors: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    document: Mapped["DocumentORM"] = relationship(back_populates="parse_report")


class ConflictReviewORM(Base):
    """Phase 4 Sprint 2 — one row per detected conflict pair.

    Populated by ``application/detect_conflicts.py`` (Cypher patterns over
    the Phase 3 graph). The UNIQUE composite (entity_label, entity_key,
    relation_type, target_key, existing_chunk_id, incoming_chunk_id)
    makes re-runs idempotent — same pair never produces a duplicate row.

    Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5.
    Plan ref: specs/phase-4-corpus-lifecycle/plan.md §4.4.
    """

    __tablename__ = "conflict_reviews"
    __table_args__ = (
        UniqueConstraint(
            "entity_label", "entity_key", "relation_type",
            "target_key", "existing_chunk_id", "incoming_chunk_id",
            name="uq_conflict_reviews_idempotent",
        ),
        CheckConstraint(
            "type IN ('dose', 'contradict', 'interaction', "
            "'category', 'naming', 'topic')",
            name="ck_conflict_reviews_type",
        ),
        CheckConstraint(
            "severity IN ('HITL_REQUIRED', 'AUTO_RESOLVED')",
            name="ck_conflict_reviews_severity",
        ),
        CheckConstraint(
            "status IN ('pending', 'resolved', 'auto_resolved', "
            "'dismissed', 'deferred')",
            name="ck_conflict_reviews_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4,
    )

    # Classification.
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)

    # Entity that the conflict centres on (the (entity)-[r]->(target) pair).
    entity_label: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_key: Mapped[str] = mapped_column(String(256), nullable=False)
    relation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_label: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_key: Mapped[str | None] = mapped_column(String(256), nullable=True)

    # Existing-side snapshot (older edge in the pair).
    existing_doc_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    existing_chunk_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chunks.id", ondelete="CASCADE"),
        nullable=False,
    )
    existing_props: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    # Incoming-side snapshot.
    incoming_doc_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    incoming_chunk_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chunks.id", ondelete="CASCADE"),
        nullable=False,
    )
    incoming_props: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    # Resolution lifecycle.
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending",
    )
    resolution: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class TaxonomyAliasDynORM(Base):
    """Phase 4 Sprint 5 — runtime overlay over the static DRUG/CONDITION_ALIASES.

    ``normalize_drug`` / ``normalize_condition`` consult this table FIRST.
    Curator-approved aliases (via /curate/taxonomy or manual entry) land
    here; the yearly ``scripts/flatten_dynamic_aliases.py`` exports them
    to a PR that promotes them into the static dict.

    Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
    """

    __tablename__ = "taxonomy_aliases_dynamic"
    __table_args__ = (
        UniqueConstraint(
            "kind", "raw_value", name="uq_taxonomy_alias_dyn_per_kind",
        ),
        CheckConstraint(
            "kind IN ('drug', 'condition')",
            name="ck_taxonomy_alias_dyn_kind",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    raw_value: Mapped[str] = mapped_column(String(256), nullable=False)
    canonical: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    created_by_suggestion_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True,
    )
    created_by: Mapped[str] = mapped_column(
        String(128), nullable=False, server_default="localhost",
    )


class TaxonomySuggestionORM(Base):
    """Phase 4 Sprint 5 — pending cluster of similar entity values.

    Created by ``application/mine_taxonomy_suggestions.py`` after each
    ``IngestionRun``. Curator resolves at ``/curate/taxonomy``; on approve
    the cluster members get written to ``taxonomy_aliases_dynamic`` and
    the source documents are re-tagged.

    Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
    """

    __tablename__ = "taxonomy_suggestions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('drug', 'condition')",
            name="ck_taxonomy_suggestions_kind",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'archived')",
            name="ck_taxonomy_suggestions_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # cluster_members shape:
    #   [{"value": str, "count": int, "sample_chunk_ids": [str, ...]}]
    cluster_members: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False,
    )
    suggested_canonical: Mapped[str] = mapped_column(String(256), nullable=False)
    approved_canonical: Mapped[str | None] = mapped_column(
        String(256), nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending",
    )
    source_run_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True,
    )
    source_doc_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default="[]",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    resolved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
