"""Phase 4 Sprint 5 — taxonomy auto-suggest tables.

Two tables that together enable curator-driven self-tuning taxonomy:

* ``taxonomy_aliases_dynamic`` — overlay over the static Python dicts in
  ``apps/backend/src/vetdoc/domain/taxonomy.py``. ``normalize_drug/condition``
  check this table FIRST (with a 60s LRU cache to keep hot-path latency
  flat). Curator-approved aliases land here at runtime — no PR / redeploy
  required.

* ``taxonomy_suggestions`` — pending clusters surfaced by the mining job
  ``application/mine_taxonomy_suggestions.py``. Each row is a group of
  raw entity values judged similar enough to share a canonical form,
  awaiting curator review at ``/curate/taxonomy``.

Spec ref: ``specs/phase-4-corpus-lifecycle/spec.md §FR-10``.
Plan ref: ``specs/phase-4-corpus-lifecycle/plan.md §4.2b`` + §8 Sprint 5.

Revision ID: 0012_taxonomy_suggestions
Revises: 0011_conflict_reviews
Create Date: 2026-05-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID

revision: str = "0012_taxonomy_suggestions"
down_revision: str | None = "0011_conflict_reviews"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


KINDS = ("drug", "condition")
SUGGESTION_STATUSES = ("pending", "approved", "rejected", "archived")


def upgrade() -> None:
    # ── Overlay table: curator-approved aliases (DB > static dict) ──────
    op.create_table(
        "taxonomy_aliases_dynamic",
        sa.Column(
            "id",
            PG_UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        # Closed-set kind discriminator.
        sa.Column("kind", sa.String(16), nullable=False),
        # ``raw_value`` is lowercased on write — normalize_*() lowercases
        # the lookup key the same way. We do NOT collapse whitespace at
        # the DB layer; the normalize helpers trim the input.
        sa.Column("raw_value", sa.String(256), nullable=False),
        sa.Column("canonical", sa.String(256), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        # Provenance — nullable so manual /curate/taxonomy entries don't
        # need a phony pending suggestion row.
        sa.Column("created_by_suggestion_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_by",
            sa.String(128),
            nullable=False,
            server_default="localhost",
        ),
        sa.UniqueConstraint(
            "kind", "raw_value", name="uq_taxonomy_alias_dyn_per_kind",
        ),
        sa.CheckConstraint(
            "kind IN ('drug', 'condition')",
            name="ck_taxonomy_alias_dyn_kind",
        ),
    )
    op.create_index(
        "idx_taxonomy_alias_dyn_lookup",
        "taxonomy_aliases_dynamic",
        ["kind", "raw_value"],
    )

    # ── Suggestion queue: pending clusters from the mining job ──────────
    op.create_table(
        "taxonomy_suggestions",
        sa.Column(
            "id",
            PG_UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        # cluster_members shape:
        #   [{"value": str, "count": int, "sample_chunk_ids": [str, ...]}]
        sa.Column("cluster_members", JSONB, nullable=False),
        # Most-frequent member at mine time. Curator may override via
        # approved_canonical on approve.
        sa.Column("suggested_canonical", sa.String(256), nullable=False),
        sa.Column("approved_canonical", sa.String(256), nullable=True),
        sa.Column(
            "status",
            sa.String(16),
            nullable=False,
            server_default="pending",
        ),
        # Trace which run produced the cluster (nullable for manual mine).
        sa.Column("source_run_id", PG_UUID(as_uuid=True), nullable=True),
        # JSONB list of doc UUIDs that contributed any member to this
        # cluster. Used at approve time to scope retag.
        sa.Column(
            "source_doc_ids",
            JSONB,
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.String(128), nullable=True),
        sa.Column("note", sa.Text, nullable=True),
        sa.CheckConstraint(
            "kind IN ('drug', 'condition')",
            name="ck_taxonomy_suggestions_kind",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'archived')",
            name="ck_taxonomy_suggestions_status",
        ),
    )
    # Partial index — pending is the most-queried slice (curator UI badge,
    # default list filter).
    op.create_index(
        "idx_taxonomy_suggestions_pending",
        "taxonomy_suggestions",
        ["status", "kind"],
        postgresql_where=sa.text("status='pending'"),
    )
    # Auto-archive sweep (Sprint 5 step 14) reads by age.
    op.create_index(
        "idx_taxonomy_suggestions_age",
        "taxonomy_suggestions",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_taxonomy_suggestions_age", table_name="taxonomy_suggestions",
    )
    op.drop_index(
        "idx_taxonomy_suggestions_pending", table_name="taxonomy_suggestions",
    )
    op.drop_table("taxonomy_suggestions")
    op.drop_index(
        "idx_taxonomy_alias_dyn_lookup", table_name="taxonomy_aliases_dynamic",
    )
    op.drop_table("taxonomy_aliases_dynamic")
