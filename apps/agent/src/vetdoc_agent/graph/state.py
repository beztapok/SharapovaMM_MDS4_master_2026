"""LangGraph state for the Phase 2 agent.

`AgentState` is a TypedDict — LangGraph's preferred shape (immutable
return from nodes; merge happens via the framework). Fields fall into
three buckets:

  Input          — query, session, history, override_lang
  Preprocess     — query_language, output_language, filter_hints,
                    needs_clarification
  Retrieve       — retrieved chunks + audit
  Generate       — response text + LLM meta
  Validate       — citations + grounding + refusal verdict
  Always         — latency stopwatch

Nodes return partial dicts; LangGraph deep-merges into the running state.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

OutputLang = Literal["uk", "en"]
RefusalReason = Literal["no_data", "no_species", "clarify", "grounded"]
RetrievalMode = Literal["vector", "graph", "hybrid"]


class AgentState(TypedDict, total=False):
    # ── Input ────────────────────────────────────────────────────────────
    query: str
    session_id: str          # string for JSON-friendly storage
    history: list[dict]      # [{role, content}, ...] — Sprint 6 populates
    output_language_override: OutputLang | None  # request param
    # Phase 3 Sprint 3: retrieval mode toggle. Default "vector" preserves
    # Phase 2 behavior; Sprint 4 acceptance flips default to "hybrid".
    retrieval_mode: RetrievalMode | None

    # ── Preprocess ───────────────────────────────────────────────────────
    query_language: str            # ISO-639 (or "und")
    output_language: OutputLang    # FR-4 closed set
    species: str | None
    drug_terms: list[str]
    condition_terms: list[str]
    needs_clarification: bool
    # Sprint 7 Fix B: routes retriever to k=20/λ=0.7 for list-style queries.
    # Phase 3 Sprint 3: extended with "multi_hop" — routes hybrid retrieval.
    query_intent: str              # "list" | "factual" | "definitional" | "multi_hop"
    # Entities matched against graph node-keys; populated by preprocess and
    # consumed by core/graph_retriever. Shape: {drug:[str], condition:[str],
    # species:[str], topic:[str]}. Empty lists are valid (graph node may
    # still expand via 2-hop traversal from species+drug if both present).
    graph_entities: dict           # {drug:[...], condition:[...], species:[...], topic:[...]}

    # ── Retrieve ─────────────────────────────────────────────────────────
    # Stored as list of dicts (not RetrievedChunk dataclasses) so the
    # state is JSON-serializable for PostgresSaver in Sprint 6.
    chunks: list[dict]
    retrieval_meta: dict
    # Phase 3 Sprint 3-4: graph-retrieved chunks (parallel to `chunks`).
    # Populated by graph_retrieve node. In Sprint 4 hybrid mode, `chunks`
    # holds the merged union. Source flag tracked in retrieval_source_map.
    graph_chunks: list[dict]
    retrieval_source_map: dict     # chunk_id -> {"vector":bool,"graph":bool,"score_v":float,"score_g":float}

    # ── Generate ─────────────────────────────────────────────────────────
    response_text: str
    llm_meta: dict | None      # input_tokens, output_tokens, cost_usd, ...

    # ── Validate / refusal ───────────────────────────────────────────────
    citations: list[dict]
    grounding: dict
    refused: bool
    refusal_reason: RefusalReason | None
    # Audit Wave 1 / C1 — true when mean(chunk.distance) > threshold and
    # the response carries a prepended ⚠️ "low retrieval confidence"
    # banner. Soft trigger; ``refused`` may still be False.
    low_confidence: bool
    # Audit Wave 1 / C3 (Invariant №8) — list of triggered toxicity-warning
    # prefixes (each entry: first 80 chars of the warning text for log
    # compactness). Empty list when no rule fired. Hard safety prepend
    # applies regardless of ``refused`` — operator sees warning before
    # any answer/refusal body.
    toxicity_warnings_triggered: list[str]

    # ── Misc ─────────────────────────────────────────────────────────────
    started_at_perf: float     # time.perf_counter() at graph start
