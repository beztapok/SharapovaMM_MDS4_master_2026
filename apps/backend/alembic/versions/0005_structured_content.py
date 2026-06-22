"""Add 6 nullable columns to chunk_metadata for structured-content support.

See specs/phase-1-structured-content/spec.md §FR-SC4.

Existing chunks (without structure) keep all six fields NULL — backward
compatible. Populated when the chunker emits master+children chunks from a
VLM-extracted structured element (flowchart, procedure, matrix, ...).

We do NOT add indexes in this migration: the corpus is small (a few
hundred chunks per book) and the likely query "give me everything in
this group" is satisfied by a sequential scan filtered by document_id.
Add indexes when corpus crosses ~50k chunks (one ix_chunk_metadata_sc_id
+ one composite (sc_id, role) suffice).

Revision ID: 0005_structured_content
Revises: 0004_corrections
Create Date: 2026-05-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_structured_content"
down_revision: str | None = "0004_corrections"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # UUID grouping the master + N children chunks of one structured element.
    op.add_column(
        "chunk_metadata",
        sa.Column(
            "structured_content_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )
    # One of 6 kinds. Stored as plain VARCHAR (no ENUM) — kinds change less
    # often than VLM prompts, and adding a 7th kind shouldn't require a
    # migration.
    op.add_column(
        "chunk_metadata",
        sa.Column("structured_content_kind", sa.String(32), nullable=True),
    )
    op.add_column(
        "chunk_metadata",
        sa.Column("structured_content_role", sa.String(16), nullable=True),
    )
    op.add_column(
        "chunk_metadata",
        sa.Column("structured_content_index", sa.Integer, nullable=True),
    )
    # FK semantics enforced at the application layer rather than as a DB
    # constraint — the master chunk lives in the same `chunks` table and
    # cascading on its deletion is already handled by document-level cascade.
    op.add_column(
        "chunk_metadata",
        sa.Column(
            "parent_chunk_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )
    # Full structure JSON — only populated on master chunks. Children carry
    # just their atomic slice in `text` and rely on `parent_chunk_id` if the
    # agent needs to walk the whole structure.
    op.add_column(
        "chunk_metadata",
        sa.Column("structure", postgresql.JSONB, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("chunk_metadata", "structure")
    op.drop_column("chunk_metadata", "parent_chunk_id")
    op.drop_column("chunk_metadata", "structured_content_index")
    op.drop_column("chunk_metadata", "structured_content_role")
    op.drop_column("chunk_metadata", "structured_content_kind")
    op.drop_column("chunk_metadata", "structured_content_id")
