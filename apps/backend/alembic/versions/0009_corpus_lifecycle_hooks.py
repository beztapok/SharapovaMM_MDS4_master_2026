"""Phase 3 Sprint 0 — corpus lifecycle hook columns (Phase 4 foundation).

Adds three nullable columns to ``documents`` that Phase 3 carries into
the knowledge graph edge properties (FR-8) and Phase 4 builds full
lifecycle logic on top of:

  - ``published_year`` (INT)        — publication year for recency boost
  - ``edition`` (VARCHAR 64)        — edition string, e.g. "BSAVA 8th ed."
  - ``authority_level`` (VARCHAR 32) — free-text in Phase 3, closed enum in Phase 4

All nullable, no defaults, no backfill. Phase 1 and Phase 2 behavior
does NOT depend on these columns — strictly opt-in surface for new
uploads and Phase 4 features.

Spec ref: ``specs/phase-3-graphrag-ragas/spec.md §FR-8``.
Plan ref: ``specs/phase-3-graphrag-ragas/plan.md §4.2``.

Revision ID: 0009_corpus_lifecycle_hooks
Revises: 0008_geo_dist_content_types
Create Date: 2026-05-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_corpus_lifecycle_hooks"
down_revision: str | None = "0008_geo_dist_content_types"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("published_year", sa.Integer(), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("edition", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("authority_level", sa.String(length=32), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("documents", "authority_level")
    op.drop_column("documents", "edition")
    op.drop_column("documents", "published_year")
