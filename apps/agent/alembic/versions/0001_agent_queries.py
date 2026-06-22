"""initial agent tables: agent_sessions + agent_queries + refusal_reason enum

Revision ID: 0001_agent_queries
Revises:
Create Date: 2026-05-18

Sprint 1 schema per specs/phase-2-rag/plan.md §4.1. Tables live in the same
Postgres DB as Phase 1 but are managed by a separate Alembic env so the two
phases evolve independently.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0001_agent_queries"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Closed enum of refusal reasons — mirrors FR-2 triggers in spec.md.
    refusal_reason = postgresql.ENUM(
        "no_data", "no_species", "clarify", "grounded",
        name="refusal_reason",
        create_type=True,
    )
    refusal_reason.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "agent_sessions",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "started_at", sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"), nullable=False,
        ),
        sa.Column(
            "last_seen", sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"), nullable=False,
        ),
    )
    op.create_index(
        "idx_agent_sessions_last_seen",
        "agent_sessions", ["last_seen"],
    )

    op.create_table(
        "agent_queries",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "session_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"),
            nullable=False, index=True,
        ),
        sa.Column("query_text", sa.Text(), nullable=False),
        sa.Column("query_lang", sa.String(length=8), nullable=False),
        sa.Column("output_lang", sa.String(length=2), nullable=False),
        sa.Column("filter_hints", postgresql.JSONB(), nullable=True),
        sa.Column(
            "retrieved", postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"), nullable=False,
        ),
        sa.Column("response_text", sa.Text(), nullable=True),
        sa.Column("citations", postgresql.JSONB(), nullable=True),
        sa.Column(
            "refused", sa.Boolean(),
            server_default=sa.text("FALSE"), nullable=False,
        ),
        sa.Column(
            "refusal_reason",
            postgresql.ENUM(name="refusal_reason", create_type=False),
            nullable=True,
        ),
        sa.Column("llm_input_tokens", sa.Integer(), nullable=True),
        sa.Column("llm_output_tokens", sa.Integer(), nullable=True),
        sa.Column("llm_cost_usd", sa.Numeric(precision=10, scale=6), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"), nullable=False,
        ),
    )
    op.create_index(
        "idx_agent_queries_created",
        "agent_queries", [sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_agent_queries_refused",
        "agent_queries", ["refused"],
        postgresql_where=sa.text("refused = TRUE"),
    )


def downgrade() -> None:
    op.drop_index("idx_agent_queries_refused", table_name="agent_queries")
    op.drop_index("idx_agent_queries_created", table_name="agent_queries")
    op.drop_table("agent_queries")
    op.drop_index("idx_agent_sessions_last_seen", table_name="agent_sessions")
    op.drop_table("agent_sessions")
    op.execute("DROP TYPE refusal_reason")
