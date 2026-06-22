"""DTOs for the /api/agent/logs API (Sprint 5).

LogsListItem is the compact row shape for the table — full retrieved /
citations payloads live on /logs/{id} (LogsDetail). Keeps list response
small for fast paging.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from vetdoc_agent.schemas.query import OutputLang, RefusalReason


class LogsListItem(BaseModel):
    """Compact row for /api/agent/logs table."""

    id: UUID
    session_id: UUID
    created_at: datetime
    query_text: str
    query_lang: str
    output_lang: OutputLang
    refused: bool
    refusal_reason: RefusalReason | None
    species_hint: str | None = Field(
        default=None,
        description="Extracted from filter_hints.species — handy filter "
                    "without expanding the JSONB blob in every row.",
    )
    retrieved_count: int = 0
    citation_count: int = 0
    latency_ms: int
    llm_input_tokens: int | None = None
    llm_output_tokens: int | None = None
    llm_cost_usd: float | None = None


class LogsList(BaseModel):
    items: list[LogsListItem]
    total: int
    limit: int
    offset: int


class LogsDetail(BaseModel):
    """Full trace for one query — shown when the user expands a row."""

    id: UUID
    session_id: UUID
    created_at: datetime
    query_text: str
    query_lang: str
    output_lang: OutputLang
    filter_hints: dict[str, Any] | None
    retrieved: list[dict[str, Any]]
    response_text: str | None
    citations: list[dict[str, Any]] | None
    refused: bool
    refusal_reason: RefusalReason | None
    llm_input_tokens: int | None
    llm_output_tokens: int | None
    llm_cost_usd: float | None
    latency_ms: int
