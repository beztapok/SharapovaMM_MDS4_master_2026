"""LangGraph conditional edges + early-exit refusal nodes.

Spec.md §6 Q3 topology:

  START → preprocess → [clarify?] → retrieve → [empty/wrong species?]
        → generate → validate → END
                                ↘  (refusal_grounded branch lands here too)

Refusals are implemented as two tiny LEAF nodes (`refusal_clarify_node`,
`refusal_no_data_node`) that compose the canonical message and set
`refused=True` on the state. They live in this module (not nodes/)
because they're trivial — pure state mutations, no I/O.
"""

from __future__ import annotations

import logging
from typing import Literal

from vetdoc_agent.core.refusal import (
    refusal_clarify,
    refusal_no_data,
    refusal_no_species,
)
from vetdoc_agent.graph.state import AgentState

logger = logging.getLogger(__name__)


# ── Early-exit refusal nodes (set state, no LLM call) ───────────────────────


def refusal_clarify_node(state: AgentState) -> dict:
    """UC2 — query missing critical context (no species / drug / weight)."""
    msg = refusal_clarify(state["output_language"])
    logger.info("refusal_clarify: query=%r", state["query"][:60])
    return {
        "response_text": msg,
        "citations": [],
        "grounding": {
            "citation_count": 0, "grounded_count": 0,
            "ungrounded_count": 0, "child_to_master_resolutions": 0,
            "all_grounded": False,
        },
        "refused": True,
        "refusal_reason": "clarify",
    }


def refusal_no_data_node(state: AgentState) -> dict:
    """Zero chunks above relevance — either no species hint OR species
    hint matched but corpus has no chunks for it.

    Distinguishes between the two reasons:
      - if species hint was set AND retrieval came back empty → no_species
        (corpus DOES have chunks, just not for this animal)
      - otherwise → no_data (corpus genuinely lacks relevant info)
    """
    lang = state["output_language"]
    species = state.get("species")
    if species:
        msg = refusal_no_species(lang, species=species)
        reason = "no_species"
    else:
        msg = refusal_no_data(lang)
        reason = "no_data"
    logger.info("refusal_no_data: reason=%s species=%s", reason, species)
    return {
        "response_text": msg,
        "citations": [],
        "grounding": {
            "citation_count": 0, "grounded_count": 0,
            "ungrounded_count": 0, "child_to_master_resolutions": 0,
            "all_grounded": False,
        },
        "refused": True,
        "refusal_reason": reason,
    }


# ── Conditional edge functions (return next node name) ─────────────────────


def after_preprocess(
    state: AgentState,
) -> Literal["refusal_clarify", "retrieve", "graph_retrieve", "hybrid_merge"]:
    """Branch based on preprocess result.

    UC2 trigger — query implies a dose/treatment question but doesn't
    name species or drug → refuse with clarify message instead of
    calling Bedrock / Chroma.

    Phase 3 Sprint 4 final routing matrix:

      retrieval_mode = "vector"            → retrieve (Phase 2 MMR only)
      retrieval_mode = "graph"             → graph_retrieve (Cypher only)
      retrieval_mode = "hybrid"            → hybrid_merge (parallel vector+graph + ranker)
      retrieval_mode = None  (auto):
        intent = "multi_hop" | "list"      → hybrid_merge
        Condition anchor + (Species|Drug)  → hybrid_merge
        intent = "factual" | "definitional"→ retrieve (vector MMR)

    The "multi_hop OR list" auto-route comes from spec.md §FR-3:
    list-style queries already benefit from page coalescing (Phase 2
    Sprint 7) and now also get the cross-reference signal from graph.

    The Condition+(Species|Drug) auto-route closes a gap: factual disease
    queries ("схема при токсокарозі для собаки") never matched multi_hop
    patterns, so graph never ran for them. With Cyrillic condition
    resolution (preprocess._CONDITION_NAME_HINTS) these now carry TWO graph
    anchors — enough to clear min_anchor_hits=2 — so we route them through
    hybrid_merge. Hybrid (not graph-only) keeps the vector arm as a safety
    net: if the graph contributes nothing, the result is identical to the
    old vector-only path, so this cannot regress recall.
    """
    if state.get("needs_clarification"):
        return "refusal_clarify"

    mode = state.get("retrieval_mode")
    intent = state.get("query_intent")

    if mode == "vector":
        return "retrieve"
    if mode == "graph":
        return "graph_retrieve"
    if mode == "hybrid":
        return "hybrid_merge"

    # No explicit mode → intent-based default.
    if intent in {"multi_hop", "list"}:
        return "hybrid_merge"

    # A resolved Condition plus a second anchor (species or drug) gives the
    # graph arm the ≥2 anchors it needs to surface chunks — route to hybrid.
    has_condition = bool(state.get("condition_terms"))
    has_second_anchor = bool(state.get("species")) or bool(state.get("drug_terms"))
    if has_condition and has_second_anchor:
        return "hybrid_merge"

    return "retrieve"


def after_retrieve(
    state: AgentState,
) -> Literal["refusal_no_data", "generate"]:
    """Branch based on retrieval result.

    Zero chunks → short-circuit to refusal. Saves a Bedrock call when
    the LLM has nothing to ground on (would only hallucinate).
    """
    chunks = state.get("chunks") or []
    if len(chunks) == 0:
        return "refusal_no_data"
    return "generate"
