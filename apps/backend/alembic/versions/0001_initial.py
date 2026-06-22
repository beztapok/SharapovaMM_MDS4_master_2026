"""initial schema: documents, chunks (graph-ready), chunk_metadata, validations, ingestion_runs

Revision ID: 0001_initial
Revises:
Create Date: 2026-05-09

Plan refs:
- §4 domain model
- §4.2 chunk_metadata graph-ready format (drugs/conditions/relations as JSONB objects)
- §4.3 chunks traceability (heading_path, source_hash)
- §4.4 chunks.validation_status (Refusal Mechanism cache)
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ─── ENUMs ────────────────────────────────────────────────────────────────
    # Created explicitly (not via create_table auto-create) so we can reuse
    # the same type across multiple tables (chunks AND validations both
    # reference validation_status). For column references below we pass
    # create_type=False to suppress SQLAlchemy's duplicate CREATE TYPE.
    processing_status = postgresql.ENUM(
        "pending", "parsing", "parsed",
        "parse_reviewing", "parse_approved",
        "chunking", "chunked", "validated", "pushed", "failed",
        name="processing_status", create_type=False,
    )
    document_language = postgresql.ENUM(
        "en", "uk", "mixed", name="document_language", create_type=False,
    )
    content_type = postgresql.ENUM(
        "text", "table", "image_caption", "protocol",
        name="content_type", create_type=False,
    )
    validation_status_enum = postgresql.ENUM(
        "pending", "needs_review", "approved", "rejected", "error",
        name="validation_status", create_type=False,
    )
    validation_kind = postgresql.ENUM(
        "dosage", "contraindication", "general",
        name="validation_kind", create_type=False,
    )

    bind = op.get_bind()
    for enum in (processing_status, document_language, content_type,
                 validation_status_enum, validation_kind):
        enum.create(bind, checkfirst=True)

    # ─── documents ────────────────────────────────────────────────────────────
    op.create_table(
        "documents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("filename", sa.String(512), nullable=False),
        sa.Column("original_path", sa.Text, nullable=False),
        sa.Column("processed_path", sa.Text, nullable=True),
        sa.Column("language", document_language, nullable=False),
        sa.Column("status", processing_status, nullable=False, server_default="pending"),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_documents_status", "documents", ["status"])

    # ─── chunks (graph-ready: heading_path, source_hash, validation_status) ─
    op.create_table(
        "chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("document_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("index", sa.Integer, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("content_type", content_type, nullable=False),
        sa.Column("page_start", sa.Integer, nullable=False),
        sa.Column("page_end", sa.Integer, nullable=False),
        sa.Column("bbox", postgresql.JSONB, nullable=True),
        # Phase 1 traceability (plan §4.3)
        sa.Column("heading_path", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("source_hash", sa.String(64), nullable=False),
        # Refusal Mechanism cache (plan §4.4)
        sa.Column("validation_status", validation_status_enum,
                  nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("document_id", "index", name="uq_chunks_document_index"),
    )
    op.create_index("ix_chunks_document", "chunks", ["document_id"])
    op.create_index("ix_chunks_validation_status", "chunks",
                    ["document_id", "validation_status"])
    op.create_index("ix_chunks_source_hash", "chunks", ["source_hash"])

    # ─── chunk_metadata (graph-ready: drugs/conditions/relations as JSONB objects) ─
    op.create_table(
        "chunk_metadata",
        sa.Column("chunk_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("species", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("topics", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("drugs", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("conditions", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("dosages", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("relations", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("confidence", sa.Float, nullable=False, server_default="0.0"),
    )

    # ─── validations ──────────────────────────────────────────────────────────
    op.create_table(
        "validations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("chunk_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", validation_kind, nullable=False),
        sa.Column("status", validation_status_enum, nullable=False),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column("validated_by", sa.String(255), nullable=True),
        sa.Column("validated_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_validations_chunk", "validations", ["chunk_id"])

    # ─── ingestion_runs ───────────────────────────────────────────────────────
    op.create_table(
        "ingestion_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("document_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chroma_collection", sa.String(255), nullable=False),
        sa.Column("chunks_pushed", sa.Integer, nullable=False, server_default="0"),
        sa.Column("chunks_skipped", sa.Integer, nullable=False, server_default="0"),
        sa.Column("status", sa.String(32), nullable=False, server_default="running"),
        sa.Column("started_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_ingestion_runs_document", "ingestion_runs", ["document_id"])


def downgrade() -> None:
    op.drop_index("ix_ingestion_runs_document", table_name="ingestion_runs")
    op.drop_table("ingestion_runs")

    op.drop_index("ix_validations_chunk", table_name="validations")
    op.drop_table("validations")

    op.drop_table("chunk_metadata")

    op.drop_index("ix_chunks_source_hash", table_name="chunks")
    op.drop_index("ix_chunks_validation_status", table_name="chunks")
    op.drop_index("ix_chunks_document", table_name="chunks")
    op.drop_table("chunks")

    op.drop_index("ix_documents_status", table_name="documents")
    op.drop_table("documents")

    for enum_name in (
        "validation_kind", "validation_status", "content_type",
        "document_language", "processing_status",
    ):
        op.execute(f"DROP TYPE IF EXISTS {enum_name}")
