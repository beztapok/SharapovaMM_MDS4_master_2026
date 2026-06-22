"""Phase 1 UX-polish §13 — PDF text-layer auto-detection audit columns.

Adds two nullable columns to ``documents`` that record the outcome of
the FR-UX14 PDF text-layer detection step:

  * ``parse_ocr_used BOOLEAN NULL`` — final decision passed to Docling
    (False = text-PDF path, OCR skipped; True = scan-PDF path or
    fallback). NULL for documents parsed before this column existed.
  * ``parse_ocr_detection_reason TEXT NULL`` — human-readable reason
    surfaced to the curator on DocumentDetail badge tooltip
    (e.g. "280/350 pages have ≥500 chars text — TEXT-PDF" or
    "pypdf failed: ... — fallback to SCAN").

Both columns are NULL-able and forward-compatible — pre-existing
documents and any code path that doesn't read these columns keeps
working unchanged.

Revision ID: 0017_parse_ocr_columns
Revises: 0016_parse_progress_columns
Create date: 2026-05-25
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "0017_parse_ocr_columns"
down_revision: str | None = "0016_parse_progress_columns"
branch_labels: tuple | None = None
depends_on: tuple | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("parse_ocr_used", sa.Boolean(), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("parse_ocr_detection_reason", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("documents", "parse_ocr_detection_reason")
    op.drop_column("documents", "parse_ocr_used")
