"""parse_pages.content_classification + parse_reports already takes the
classification summary inside its existing `checks` JSONB.

Revision ID: 0003_content_classification
Revises: 0002_parse_qa_gate
Create Date: 2026-05-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_content_classification"
down_revision: str | None = "0002_parse_qa_gate"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Per-page roll-up of the classifier output.
    # Shape: {"informational_count": int, "meta_count": int, "roles": {role: count}}
    op.add_column(
        "parse_pages",
        sa.Column(
            "content_classification",
            postgresql.JSONB,
            nullable=False,
            server_default="{}",
        ),
    )


def downgrade() -> None:
    op.drop_column("parse_pages", "content_classification")
