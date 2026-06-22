"""Phase 4 refinement — add ``documents.published_month`` for same-year tiebreak.

Multiple publications can come out in the same year (e.g. BSAVA 2024
March issue vs BSAVA 2024 September issue, or a Q2 + Q4 ESCCAP update).
Auto-resolver lex order extends from ``(authority_rank, published_year)``
to ``(authority_rank, published_year, published_month)``. NULL month is
treated as 0 — if the curator didn't specify a month, the publication
is assumed older than any same-year publication with a known month.

Nullable + CHECK(1-12) — backward compat preserved (existing rows
remain unchanged with NULL month; auto-resolver falls back to year-only
comparison when both sides have NULL month).

Revision ID: 0013_lifecycle_published_month
Revises: 0012_taxonomy_suggestions
Create Date: 2026-05-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_lifecycle_published_month"
down_revision: str | None = "0012_taxonomy_suggestions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("published_month", sa.SmallInteger(), nullable=True),
    )
    # Enforce 1-12 range — NULL allowed.
    op.create_check_constraint(
        "ck_documents_published_month",
        "documents",
        "published_month IS NULL OR (published_month BETWEEN 1 AND 12)",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_documents_published_month",
        "documents",
        type_="check",
    )
    op.drop_column("documents", "published_month")
