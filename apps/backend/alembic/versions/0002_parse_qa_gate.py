"""parse_qa_gate: parse_pages, parse_reports

Revision ID: 0002_parse_qa_gate
Revises: 0001_initial
Create Date: 2026-05-09

Plan refs:
- §0.4 Parse QA Gate (architectural invariant №1)
- §4 domain model: parse_pages + parse_reports
- §5.5 Parse QA Gate API contract
- §5.6 Auto QA checks per-page and document-level
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_parse_qa_gate"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    parse_page_status = postgresql.ENUM(
        "pending", "ok", "warning", "error", "approved", "rejected",
        name="parse_page_status", create_type=False,
    )
    parse_page_status.create(op.get_bind(), checkfirst=True)

    # ─── parse_pages ──────────────────────────────────────────────────────────
    op.create_table(
        "parse_pages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("document_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("page_number", sa.Integer, nullable=False),
        sa.Column("status", parse_page_status, nullable=False, server_default="pending"),
        sa.Column("ocr_used", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("ocr_confidence", sa.Float, nullable=True),
        sa.Column("text_length", sa.Integer, nullable=False, server_default="0"),
        sa.Column("elements_count", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("warnings", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("reviewer_note", sa.Text, nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("document_id", "page_number",
                            name="uq_parse_pages_document_page"),
    )
    op.create_index("ix_parse_pages_document", "parse_pages", ["document_id"])
    op.create_index("ix_parse_pages_status", "parse_pages",
                    ["document_id", "status"])

    # ─── parse_reports ────────────────────────────────────────────────────────
    op.create_table(
        "parse_reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("document_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("documents.id", ondelete="CASCADE"),
                  unique=True, nullable=False),
        sa.Column("total_pages", sa.Integer, nullable=False),
        sa.Column("pages_ok", sa.Integer, nullable=False, server_default="0"),
        sa.Column("pages_warning", sa.Integer, nullable=False, server_default="0"),
        sa.Column("pages_error", sa.Integer, nullable=False, server_default="0"),
        sa.Column("checks", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("elements_summary", postgresql.JSONB,
                  nullable=False, server_default="{}"),
        sa.Column("can_approve", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("blocking_errors", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("parse_reports")
    op.drop_index("ix_parse_pages_status", table_name="parse_pages")
    op.drop_index("ix_parse_pages_document", table_name="parse_pages")
    op.drop_table("parse_pages")
    op.execute("DROP TYPE IF EXISTS parse_page_status")
