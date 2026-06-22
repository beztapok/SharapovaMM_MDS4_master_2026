"""Add structured-content values to the chunks.content_type enum.

The Sprint 2 structured chunker emits values like
"structured_decision_tree_master", "structured_procedure_step", etc.
These didn't exist in the original enum (text/table/image_caption/protocol),
so inserting a master chunk fails with InvalidTextRepresentationError.

Migration 0005 added the metadata columns but missed the enum extension;
this commit closes that gap. ALTER TYPE … ADD VALUE is atomic and
non-blocking on its own — no rewrite of existing rows.

Revision ID: 0006_structured_content_types
Revises: 0005_structured_content
Create Date: 2026-05-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006_structured_content_types"
down_revision: str | None = "0005_structured_content"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Twelve new content_type values cover master + each per-kind child variant.
# Listed explicitly so the migration is reviewable and reversible (the
# downgrade would require re-creating the enum without these values).
_NEW_VALUES = [
    "structured_decision_tree_master",
    "structured_decision_tree_outcome",
    "structured_procedure_master",
    "structured_procedure_step",
    "structured_matrix_master",
    "structured_matrix_cell",
    "structured_conditional_dosing_master",
    "structured_dosing_base",
    "structured_dosing_modifier",
    "structured_differential_master",
    "structured_differential_item",
    "structured_correlation_master",
    "structured_correlation_effect",
]


def upgrade() -> None:
    # ALTER TYPE ADD VALUE cannot run inside a transaction block on older
    # Postgres, but Alembic ≥1.13 with Postgres 12+ handles it. Each value
    # is added individually to avoid the "ADD VALUE … not in a transaction"
    # gotcha (alembic auto-commits between statements when each is its own
    # op call).
    for v in _NEW_VALUES:
        op.execute(f"ALTER TYPE content_type ADD VALUE IF NOT EXISTS '{v}'")


def downgrade() -> None:
    # Postgres does NOT support DROP VALUE from an enum without recreating
    # the type. Since these are additive and rows referencing them will be
    # orphaned by a downgrade, we no-op rather than risk corruption.
    # If a true downgrade is needed, manually:
    #   1. Update existing chunks to a fallback content_type (e.g. 'text').
    #   2. CREATE TYPE content_type_new AS ENUM (… without new values).
    #   3. ALTER TABLE chunks ALTER COLUMN content_type TYPE content_type_new
    #      USING content_type::text::content_type_new.
    #   4. DROP TYPE content_type; ALTER TYPE content_type_new RENAME TO content_type.
    pass
