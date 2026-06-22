"""Generate node — invoke Bedrock Haiku 4.5 with the assembled prompt.

Reads `chunks`, `query`, `output_language`, `history` from state.
Writes `response_text`, `llm_meta`.

Sprint 3 keeps sync invocation (Sprint 4 wires SSE to the API).
"""

from __future__ import annotations

import logging

from vetdoc_agent.core import llm_client
from vetdoc_agent.core.preprocess import MAX_TOKENS_BY_INTENT
from vetdoc_agent.core.prompt import build_system_prompt
from vetdoc_agent.core.retriever import RetrievedChunk
from vetdoc_agent.graph.state import AgentState

logger = logging.getLogger(__name__)


def _dict_to_chunk(d: dict) -> RetrievedChunk:
    """Re-hydrate a state-serialized chunk for prompt building."""
    return RetrievedChunk(
        chunk_id=d["chunk_id"],
        document=d.get("document", ""),
        metadata=d.get("metadata") or {},
        distance=d.get("distance"),
        pulled_as_master=d.get("pulled_as_master", False),
        triggered_by_child=d.get("triggered_by_child"),
    )


def generate_node(state: AgentState) -> dict:
    chunks = [_dict_to_chunk(d) for d in state["chunks"]]
    prompt = build_system_prompt(
        query=state["query"],
        chunks=chunks,
        output_language=state["output_language"],
        history=state.get("history") or [],
    )
    intent = state.get("query_intent") or "factual"
    result = llm_client.invoke(
        system_prompt=prompt,
        user_message=state["query"],
        max_tokens=MAX_TOKENS_BY_INTENT.get(intent),
    )
    logger.info(
        "generate: %d chars, in=%d out=%d $%.4f %.2fs",
        len(result.text), result.input_tokens, result.output_tokens,
        result.cost_usd, result.latency_seconds,
    )
    return {
        "response_text": result.text,
        "llm_meta": {
            "model_id": result.model_id,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cost_usd": result.cost_usd,
            "latency_seconds": result.latency_seconds,
            "stop_reason": result.stop_reason,
            "is_truncated": result.is_truncated,
        },
    }
