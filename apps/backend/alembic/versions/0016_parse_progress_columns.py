"""Phase 1 UX-polish FR-UX12/FR-UX13 — parse progress + stuck recovery.

Adds two nullable columns to ``documents`` so the frontend can show a
live parse progress bar AND a watchdog can detect SIGKILL'd workers:

  * ``celery_task_id VARCHAR(64) NULL`` — set by the upload endpoint
    immediately after ``parse_pdf.delay()``. Used by the reconcile
    watchdog to call ``celery inspect active`` and verify the worker
    is still owning this task. Cleared when the task reaches a
    terminal state.
  * ``parse_progress JSONB NULL`` — written by ``parse_pdf`` every N
    pages with `{current, total, percent, updated_at}`. Drives the
    UI progress bar.

Both columns are NULL-able and forward-compatible — pre-existing
documents stay valid and code that doesn't read these columns
continues to work.

Pairs with ``documents.updated_at`` heartbeat semantics: a stale
heartbeat (> 30 min) + missing Celery active task → reconcile flips
the row to ``status='failed'``.

Revision ID: 0016_parse_progress_columns
Revises: 0015_chunk_metadata_llm_seed
Create date: 2026-05-25
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0016_parse_progress_columns"
down_revision: str | None = "0015_chunk_metadata_llm_seed"
branch_labels: tuple | None = None
depends_on: tuple | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column(
            "celery_task_id",
            sa.String(length=64),
            nullable=True,
        ),
    )
    op.add_column(
        "documents",
        sa.Column(
            "parse_progress",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("documents", "parse_progress")
    op.drop_column("documents", "celery_task_id")
