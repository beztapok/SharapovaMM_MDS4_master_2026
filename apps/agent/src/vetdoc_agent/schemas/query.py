"""Pydantic v2 DTOs for the query endpoint.

Sprint 2 shape: retrieve + LLM + citations + grounding validation.
Streaming arrives in Sprint 4 (SSE event types live alongside this
file then). Refusal `reason` enum lands in Sprint 3 (typed enum here).
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

OutputLang = Literal["uk", "en"]
# Closed set for refusal reason — mirrors agent_queries.refusal_reason
# ENUM. Sprint 2 only populates "no_data" (zero retrieved chunks). Sprint
# 3 wires the rest.
RefusalReason = Literal["no_data", "no_species", "clarify", "grounded"]
# Phase 3 Sprint 3 — retrieval mode override on the API.
RetrievalMode = Literal["vector", "graph", "hybrid"]


class QueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    session_id: UUID | None = Field(
        default=None,
        description=(
            "Optional client-supplied session UUID. If omitted, the server "
            "creates a new agent_sessions row (Sprint 6). Frontend keeps "
            "this in useState across the chat for FR-5 conversational state."
        ),
    )
    output_language: OutputLang | None = Field(
        default=None,
        description=(
            "Override FR-4 default (UA). EN-speaking operators can force "
            "English replies by passing 'en'. RU/PL/DE inputs without "
            "override default to UA per FR-4 closed set."
        ),
    )
    retrieval_mode: RetrievalMode | None = Field(
        default=None,
        description=(
            "Phase 3 Sprint 3 — pick the retrieval strategy. 'vector' = "
            "Phase 2 MMR baseline; 'graph' = Cypher-only (multi-hop); "
            "'hybrid' = U-Retrieval (Sprint 4 will fan out to parallel "
            "vector+graph and merge). None → auto-route by query intent "
            "(multi_hop intent → graph; everything else → vector)."
        ),
    )


class RetrievedChunkOut(BaseModel):
    """Compact view of a retrieved chunk for API response + frontend debug."""

    chunk_id: str
    content_type: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    heading_path: str | None = None
    document_title: str | None = None
    distance: float | None = None
    pulled_as_master: bool = False
    triggered_by_child: str | None = None
    text_preview: str = Field(
        description="First 200 chars of the chunk — full text NOT returned "
                    "to keep payload small.",
    )


class CitationOut(BaseModel):
    """One citation extracted from the LLM answer + its grounding status."""

    raw: str
    document_title: str
    heading_path: str | None = None
    page_start: int
    page_end: int
    matched_chunk_id: str | None = Field(
        default=None,
        description=(
            "Chunk ID this citation maps to via title+page overlap. "
            "None = ungrounded → Sprint 3 will trigger refusal_grounded."
        ),
    )
    resolved_to_master: bool = Field(
        default=False,
        description=(
            "True if the matched chunk was a structured-content child "
            "but we upgraded the citation to its master per FR-3."
        ),
    )


class LLMMeta(BaseModel):
    """Cost + latency + truncation metadata from the Bedrock call."""

    model_id: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_seconds: float
    stop_reason: str
    is_truncated: bool


class QueryResponse(BaseModel):
    """Sprint 2 shape — retrieve + LLM + citations + grounding metrics.

    Sprint 4 will switch the endpoint to SSE streaming; this dataclass
    stays as the FINAL event payload of that stream.
    """

    sprint: str = "3"
    query: str
    session_id: UUID
    output_language: OutputLang

    # Generation
    answer: str = Field(
        description="The agent's natural-language reply. Empty when refused.",
    )
    refused: bool = False
    refusal_reason: RefusalReason | None = None

    # Trace
    retrieved: list[RetrievedChunkOut]
    citations: list[CitationOut]
    grounding: dict = Field(
        description="grounded_count / ungrounded_count / all_grounded etc.",
    )
    retrieval_meta: dict
    llm_meta: LLMMeta | None = Field(
        default=None,
        description="None when the agent refused before invoking the LLM "
                    "(e.g. zero retrieved chunks).",
    )
