"""Phase 4 Sprint 0 — corpus lifecycle v2.

Extends Phase 3's lifecycle hooks (migration 0009) with the
foundation Phase 4 needs:

  documents
    + supersedes_doc_id UUID NULL (foreign key → documents.id, SET NULL on delete)
    + publisher VARCHAR(128) NULL
    + CHECK constraint on authority_level: NULL or one of the
      4 canonical values {peer_reviewed, guideline, textbook, clinic_internal}

  chunks
    + deprecated_at TIMESTAMP WITH TIME ZONE NULL
    + superseded_by_chunk_id UUID NULL (foreign key → chunks.id, SET NULL on delete)
    + index on deprecated_at (partial, only WHERE deprecated_at IS NOT NULL)

All new columns nullable; no defaults; no backfill. Phase 1 / Phase 2 /
Phase 3 behaviour unchanged for documents and chunks that don't have
these fields populated.

Spec ref: ``specs/phase-4-corpus-lifecycle/spec.md §FR-1``.
Plan ref: ``specs/phase-4-corpus-lifecycle/plan.md §4.1``.

Revision ID: 0010_corpus_lifecycle_v2
Revises: 0009_corpus_lifecycle_hooks
Create Date: 2026-05-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

revision: str = "0010_corpus_lifecycle_v2"
down_revision: str | None = "0009_corpus_lifecycle_hooks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Closed set of valid authority levels for documents. Mirrors spec.md §6 Q3.
AUTHORITY_LEVELS = ("peer_reviewed", "guideline", "textbook", "clinic_internal")


def upgrade() -> None:
    # ── documents ──────────────────────────────────────────────────────────
    op.add_column(
        "documents",
        sa.Column(
            "supersedes_doc_id",
            PG_UUID(as_uuid=True),
            sa.ForeignKey("documents.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "documents",
        sa.Column("publisher", sa.String(length=128), nullable=True),
    )
    # CHECK constraint enforces 4-level authority enum at DB layer.
    # Phase 3 left authority_level as free-text VARCHAR(32); Phase 4
    # closes it. NULL still allowed (backward compat with Phase 3 docs).
    op.create_check_constraint(
        "ck_documents_authority_level",
        "documents",
        f"authority_level IS NULL OR authority_level IN "
        f"({', '.join(repr(v) for v in AUTHORITY_LEVELS)})",
    )

    # ── chunks ─────────────────────────────────────────────────────────────
    op.add_column(
        "chunks",
        sa.Column("deprecated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "chunks",
        sa.Column(
            "superseded_by_chunk_id",
            PG_UUID(as_uuid=True),
            sa.ForeignKey("chunks.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    # Partial index — only rows that ARE deprecated; default retrieval
    # query (Phase 2/3) filters WHERE deprecated_at IS NULL which the
    # planner uses with this index inverted.
    op.create_index(
        "idx_chunks_deprecated",
        "chunks",
        ["deprecated_at"],
        postgresql_where=sa.text("deprecated_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("idx_chunks_deprecated", table_name="chunks")
    op.drop_column("chunks", "superseded_by_chunk_id")
    op.drop_column("chunks", "deprecated_at")
    op.drop_constraint("ck_documents_authority_level", "documents", type_="check")
    op.drop_column("documents", "publisher")
    op.drop_column("documents", "supersedes_doc_id")
