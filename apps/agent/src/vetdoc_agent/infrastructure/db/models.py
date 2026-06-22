"""SQLAlchemy ORM for agent-owned tables.

Two tables managed by the agent's own Alembic env:
  * agent_sessions — one row per chat session (24h TTL per FR-5/Q6)
  * agent_queries  — one row per query + response + retrieval trace (FR-7)

Phase 1 tables (chunks, chunk_metadata, documents) are read via raw SQL
or via a reflected/imported ORM from the backend package — we do NOT
re-declare them here to avoid double schema-of-record.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum as SQLEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# Closed enum of refusal reasons — mirrors FR-2 triggers in spec.md §3.
# Stored as a Postgres ENUM so Phase 2 logs are queryable
# (`SELECT count(*) FROM agent_queries WHERE refusal_reason='no_species'`).
RefusalReasonEnum = SQLEnum(
    "no_data",
    "no_species",
    "clarify",
    "grounded",
    name="refusal_reason",
    create_type=False,  # created explicitly in the Alembic migration
)


class AgentSessionORM(Base):
    __tablename__ = "agent_sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("NOW()"), nullable=False,
    )
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("NOW()"), nullable=False,
    )

    queries: Mapped[list["AgentQueryORM"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class AgentQueryORM(Base):
    """Full trace of one query → response cycle.

    Logged in the END node of the LangGraph. Refused responses also get
    a row (with refusal_reason set + response_text NULL) — the curator
    page uses these to find corpus gaps.
    """

    __tablename__ = "agent_queries"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("agent_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Input
    query_text: Mapped[str] = mapped_column(Text, nullable=False)
    query_lang: Mapped[str] = mapped_column(String(8), nullable=False)  # ISO-639

    # Decided output language (closed set "uk" | "en" per FR-4)
    output_lang: Mapped[str] = mapped_column(String(2), nullable=False)

    # Preprocess output — species/drug/condition hints extracted from query
    filter_hints: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Retrieval trace — list of dicts: {chunk_id, score, content_type,
    # heading_path, page_start, page_end, structured_content_role?,
    # pulled_as_master?}
    retrieved: Mapped[list[dict]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb"),
    )

    # Response
    response_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    citations: Mapped[list[dict] | None] = mapped_column(JSONB, nullable=True)

    # Refusal
    refused: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("FALSE"),
    )
    refusal_reason: Mapped[str | None] = mapped_column(
        RefusalReasonEnum, nullable=True,
    )

    # LLM usage (for cost dashboards and Q2 fallback decisions)
    llm_input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    llm_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    llm_cost_usd: Mapped[float | None] = mapped_column(Numeric(10, 6), nullable=True)

    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("NOW()"),
        nullable=False, index=True,
    )

    session: Mapped["AgentSessionORM"] = relationship(back_populates="queries")
