"""Phase 4 Sprint 2 — conflict_reviews table.

Holds one row per detected conflict pair (an existing+incoming edge tuple).
``detect_conflicts.py`` scans the graph after each IngestionRun, emits
rows here; ``/curate/conflicts`` UI (Sprint 4) reads them; the bilateral
resolve endpoint (Sprint 3) updates ``status`` + ``resolution`` and
optionally writes ``chunks.deprecated_at``.

The UNIQUE composite ``uq_conflict_reviews_idempotent`` makes re-runs
safe — same conflict-pair never produces a duplicate row.

Spec ref: ``specs/phase-4-corpus-lifecycle/spec.md §FR-5``.
Plan ref: ``specs/phase-4-corpus-lifecycle/plan.md §4.2``.

Revision ID: 0011_conflict_reviews
Revises: 0010_corpus_lifecycle_v2
Create Date: 2026-05-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID

revision: str = "0011_conflict_reviews"
down_revision: str | None = "0010_corpus_lifecycle_v2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Closed enums mirrored from spec §FR-5. Same source-of-truth pattern
# as Sprint 0's AUTHORITY_LEVELS.
CONFLICT_TYPES = ("dose", "contradict", "interaction", "category", "naming", "topic")
SEVERITY_TIERS = ("HITL_REQUIRED", "AUTO_RESOLVED")
STATUSES = ("pending", "resolved", "auto_resolved", "dismissed", "deferred")


def upgrade() -> None:
    op.create_table(
        "conflict_reviews",
        sa.Column(
            "id",
            PG_UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        # Classification.
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        # Entity that the conflict centres on.
        sa.Column("entity_label", sa.String(32), nullable=False),
        sa.Column("entity_key", sa.String(256), nullable=False),
        sa.Column("relation_type", sa.String(64), nullable=False),
        sa.Column("target_label", sa.String(32), nullable=True),
        sa.Column("target_key", sa.String(256), nullable=True),
        # Existing side (older edge in the pair).
        sa.Column(
            "existing_doc_id",
            PG_UUID(as_uuid=True),
            sa.ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "existing_chunk_id",
            PG_UUID(as_uuid=True),
            sa.ForeignKey("chunks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("existing_props", JSONB, nullable=False),
        # Incoming side (newer edge that triggered the conflict).
        sa.Column(
            "incoming_doc_id",
            PG_UUID(as_uuid=True),
            sa.ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "incoming_chunk_id",
            PG_UUID(as_uuid=True),
            sa.ForeignKey("chunks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("incoming_props", JSONB, nullable=False),
        # Resolution lifecycle.
        sa.Column(
            "status", sa.String(16), nullable=False, server_default="pending",
        ),
        sa.Column("resolution", JSONB, nullable=True),
        sa.Column("resolved_by", sa.String(128), nullable=True),
        sa.Column(
            "resolved_at", sa.DateTime(timezone=True), nullable=True,
        ),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        # CHECK constraints — mirror the closed enums at the DB layer.
        sa.CheckConstraint(
            "type IN ('dose', 'contradict', 'interaction', "
            "'category', 'naming', 'topic')",
            name="ck_conflict_reviews_type",
        ),
        sa.CheckConstraint(
            "severity IN ('HITL_REQUIRED', 'AUTO_RESOLVED')",
            name="ck_conflict_reviews_severity",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'resolved', 'auto_resolved', "
            "'dismissed', 'deferred')",
            name="ck_conflict_reviews_status",
        ),
        # Idempotency guard — re-run of detect_conflicts on the same pair
        # must NOT create a second row.
        sa.UniqueConstraint(
            "entity_label", "entity_key", "relation_type",
            "target_key", "existing_chunk_id", "incoming_chunk_id",
            name="uq_conflict_reviews_idempotent",
        ),
    )
    # Partial index — pending conflicts are what the curator UI reads most.
    op.create_index(
        "idx_conflict_reviews_pending",
        "conflict_reviews",
        ["status"],
        postgresql_where=sa.text("status='pending'"),
    )
    # Per-doc-pair lookup for "show me conflicts between these two docs".
    op.create_index(
        "idx_conflict_reviews_doc_pair",
        "conflict_reviews",
        ["existing_doc_id", "incoming_doc_id"],
    )


def downgrade() -> None:
    op.drop_index("idx_conflict_reviews_doc_pair", table_name="conflict_reviews")
    op.drop_index("idx_conflict_reviews_pending", table_name="conflict_reviews")
    op.drop_table("conflict_reviews")
