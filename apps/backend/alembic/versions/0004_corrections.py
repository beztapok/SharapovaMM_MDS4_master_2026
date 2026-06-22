"""Element overrides on parse_pages + correction_rules table.

Patch: Interactive Element Correction & Region Re-parse.

  parse_pages.element_overrides JSONB:
    Per-page array of reviewer corrections — type overrides, inclusion
    toggles, and re-parse results. Stored on the page row (not the chunk)
    because the chunker reads them when rebuilding chunks.

  correction_rules table:
    Reusable rules. When a reviewer corrects an element they may flag
    "save as rule" — the rule is stored here and re-applied automatically
    on future documents during parse_pdf.

Revision ID: 0004_corrections
Revises: 0003_content_classification
Create Date: 2026-05-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_corrections"
down_revision: str | None = "0003_content_classification"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- parse_pages.element_overrides ---------------------------------------
    # Per-page list of overrides, each: {
    #   "element_index": int,
    #   "override_type": "type_change" | "inclusion_toggle" | "reparse",
    #   "old_value": str | null,
    #   "new_value": str | null,           # e.g. "table" for type_change
    #   "include_in_chunks": bool | null,  # for inclusion_toggle only
    #   "reason": str,
    #   "rule_id": uuid | null,            # if rule was created from this
    #   "reparse_result": dict | null,     # for reparse only
    #   "created_at": iso8601
    # }
    op.add_column(
        "parse_pages",
        sa.Column(
            "element_overrides",
            postgresql.JSONB,
            nullable=False,
            server_default="[]",
        ),
    )

    # --- correction_rules ----------------------------------------------------
    op.create_table(
        "correction_rules",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),

        # Provenance — which doc / page / element triggered this rule's creation.
        # All nullable: rules can be created manually via the API too.
        sa.Column(
            "source_document_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("documents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source_page_no", sa.Integer, nullable=True),
        sa.Column("source_element_index", sa.Integer, nullable=True),

        # Matcher (JSON). See domain/correction_rule.py for the closed shape.
        # Example: {"docling_label": "picture", "text_matches": "^Таблиця \\d+:"}
        sa.Column("condition", postgresql.JSONB, nullable=False),

        # Action (JSON).
        # Example: {"set_label": "document_index", "set_content_role": "toc"}
        sa.Column("action", postgresql.JSONB, nullable=False),

        sa.Column("description", sa.Text, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("times_applied", sa.Integer, nullable=False, server_default="0"),

        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )

    # Active-rules index — engine fetches WHERE is_active = TRUE on every parse.
    op.create_index(
        "ix_correction_rules_is_active",
        "correction_rules",
        ["is_active"],
    )


def downgrade() -> None:
    op.drop_index("ix_correction_rules_is_active", table_name="correction_rules")
    op.drop_table("correction_rules")
    op.drop_column("parse_pages", "element_overrides")
