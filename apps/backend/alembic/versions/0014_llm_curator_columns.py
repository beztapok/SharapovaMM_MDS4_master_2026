"""Phase 5 Sprint 0 — LLM Curator columns.

Adds storage for the Phase 5 LLM curator assistant:

  * ``documents`` — 5 new columns track cost preview/gate state
    (NFR-1 tiered gates) and the audit trail for force-runs (UC5-8).
  * ``parse_pages`` — 2 new JSONB columns hold per-page LLM advice
    (group/merge hints from FR-2/FR-3) plus a boolean flag for the
    page-isolated failure mode (NFR-3, plan §1 A5).

All columns are NULL-able (NOT NULL only on the boolean failure flag,
default ``false``) so the migration is forward-compatible — code that
predates Phase 5 keeps working without modification. Backward-compat
(downgrade) drops everything; spec ref ``phase-5-llm-curator/spec.md
§NFR-1`` covers the rollback contract.

Revision ID: 0014_llm_curator_columns
Revises: 0013_lifecycle_published_month
Create date: 2026-05-25
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0014_llm_curator_columns"
down_revision: str | None = "0013_lifecycle_published_month"
branch_labels: tuple | None = None
depends_on: tuple | None = None


def upgrade() -> None:
    # ──────────────────── documents: cost preview + gate state ──────────────
    #
    # Five columns track the lifecycle of LLM curator on this document:
    #
    #   llm_cost_estimate_usd   — set by FR-8 estimator BEFORE any API call.
    #                             Pure pre-flight projection. NULL until
    #                             estimator has run.
    #   llm_cost_actual_usd     — running total, updated by llm_curator
    #                             task every 10 pages. NULL until task starts.
    #   llm_skipped_reason      — closed enum (cost_too_high | bedrock_outage
    #                             | user_disabled). NULL when not skipped.
    #   llm_forced_run_at       — when the curator explicitly force-ran
    #                             a red-tier doc through UC5-8. NULL otherwise.
    #   llm_passes_completed    — CSV of pass names that finished, e.g.
    #                             "role,group". Allows resume after
    #                             partial failure (NFR-3).
    op.add_column(
        "documents",
        sa.Column(
            "llm_cost_estimate_usd",
            sa.Float(),
            nullable=True,
        ),
    )
    op.add_column(
        "documents",
        sa.Column(
            "llm_cost_actual_usd",
            sa.Float(),
            nullable=True,
        ),
    )
    op.add_column(
        "documents",
        sa.Column(
            "llm_skipped_reason",
            sa.String(length=64),
            nullable=True,
        ),
    )
    op.add_column(
        "documents",
        sa.Column(
            "llm_forced_run_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "documents",
        sa.Column(
            "llm_passes_completed",
            sa.String(length=64),
            nullable=True,
        ),
    )

    # ──────────────────── parse_pages: per-page LLM advice ──────────────────
    #
    # FR-2 group hints + FR-3 merge hints are page-scoped because the LLM
    # batches one call per page (plan §1 A3). JSONB lets us store the full
    # rationale + members list without inventing a new table.
    #
    # llm_failed: NFR-3 page-isolated failure mode. A single bad page
    # doesn't kill the whole document — task marks just that page and
    # continues.
    op.add_column(
        "parse_pages",
        sa.Column(
            "llm_group_hints",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.add_column(
        "parse_pages",
        sa.Column(
            "llm_merge_hints",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.add_column(
        "parse_pages",
        sa.Column(
            "llm_failed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    # Drop in reverse order — pages first (they reference no FKs), then
    # documents. NULL-able columns mean no data migration required.
    op.drop_column("parse_pages", "llm_failed")
    op.drop_column("parse_pages", "llm_merge_hints")
    op.drop_column("parse_pages", "llm_group_hints")
    op.drop_column("documents", "llm_passes_completed")
    op.drop_column("documents", "llm_forced_run_at")
    op.drop_column("documents", "llm_skipped_reason")
    op.drop_column("documents", "llm_cost_actual_usd")
    op.drop_column("documents", "llm_cost_estimate_usd")
