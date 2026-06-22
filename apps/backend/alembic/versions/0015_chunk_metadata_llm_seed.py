"""Phase 5 Sprint 3 — chunk_metadata.llm_seed JSONB.

FR-4 metadata seeding: after chunking + the role/group/merge passes,
the LLM curator runs a per-chunk metadata extraction pass and stores
its proposal in ``chunk_metadata.llm_seed``. The MetadataEditor frontend
reads this column and pre-fills its inputs so the curator reviews +
commits seed values rather than typing them by hand.

Nullable JSONB — chunks created before the seed pass ran remain valid
(the editor falls back to empty fields). Existing canonical columns
(species, drugs, dosages, etc.) are NOT touched; the seed is advice
the curator commits via the existing ``PATCH /chunks/{id}/metadata``
endpoint.

Spec ref: ``phase-5-llm-curator/spec.md §FR-4``.

Revision ID: 0015_chunk_metadata_llm_seed
Revises: 0014_llm_curator_columns
Create date: 2026-05-25
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0015_chunk_metadata_llm_seed"
down_revision: str | None = "0014_llm_curator_columns"
branch_labels: tuple | None = None
depends_on: tuple | None = None


def upgrade() -> None:
    op.add_column(
        "chunk_metadata",
        sa.Column(
            "llm_seed",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("chunk_metadata", "llm_seed")
