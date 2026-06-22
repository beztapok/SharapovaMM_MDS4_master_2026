"""Phase 3 Sprint 4 — U-Retrieval hybrid merge LangGraph node.

Fans out vector + graph retrieval in parallel via ``asyncio.gather``,
then runs ``core/hybrid_ranker.merge_chunks`` for the union.

Why a single node fans out two retrievers (vs. LangGraph ``Send``):
  * Two simple I/O tasks (Cypher + Chroma) — ``asyncio.gather`` is the
    minimal-machinery option; no state-merge boilerplate.
  * If we later want a 3rd retriever (e.g. BM25), we revisit and
    consider moving to Send-based fan-out. Until then, simpler wins.

Fallback (NFR resilience):
  * Graph retrieval failure → log warning, return vector-only result.
    The opposite (vector down, graph up) also degrades gracefully —
    the merged list just becomes graph-only.
  * Both down → empty list; ``after_retrieve`` then refuses with
    ``no_data`` (Phase 2 semantics).

Neo4j client plumbing — same as ``graph_retrieve_node``: comes through
``RunnableConfig.configurable.neo4j_client``, NOT through state.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig

from vetdoc_agent.core.graph_retriever import retrieve_graph
from vetdoc_agent.core.hybrid_ranker import merge_chunks
from vetdoc_agent.core.preprocess import RETRIEVAL_CONFIG_BY_INTENT
from vetdoc_agent.core.retriever import retrieve
from vetdoc_agent.graph.nodes.graph_retrieve import _resolve_neo4j_client
from vetdoc_agent.graph.state import AgentState
from vetdoc_agent.infrastructure.db.session import get_sessionmaker

logger = logging.getLogger(__name__)


def _retrieved_chunk_to_dict(c) -> dict[str, Any]:
    return {
        "chunk_id": c.chunk_id,
        "document": c.document,
        "metadata": c.metadata,
        "distance": c.distance,
        "pulled_as_master": c.pulled_as_master,
        "triggered_by_child": c.triggered_by_child,
    }


async def _vector_arm(state: AgentState) -> tuple[list[dict], dict]:
    """Run the Phase 2 MMR retriever. Returns (serialized_chunks, meta_extras).

    Never raises — vector arm failure should not kill the hybrid request.
    """
    query = state["query"]
    species = state.get("species")
    intent = state.get("query_intent") or "factual"
    cfg = RETRIEVAL_CONFIG_BY_INTENT.get(intent, RETRIEVAL_CONFIG_BY_INTENT["factual"])
    try:
        sessionmaker = get_sessionmaker()
        async with sessionmaker() as session:
            chunks = await retrieve(
                query,
                session=session,
                species=species,
                k=int(cfg["k"]),
                fetch_k=int(cfg["fetch_k"]),
                lambda_mult=float(cfg["lambda_mult"]),
                two_pass_top_k=int(cfg.get("two_pass_top_k", 0)),
                coalesce_pages_min_hits=int(cfg.get("coalesce_pages_min_hits", 0)),
            )
        return (
            [_retrieved_chunk_to_dict(c) for c in chunks],
            {"retrieval_cfg": cfg, "master_pulls_count": sum(1 for c in chunks if c.pulled_as_master)},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("hybrid vector arm failed: %s", exc)
        return [], {"error": str(exc)[:200]}


async def _graph_arm(state: AgentState, neo4j) -> tuple[list[dict], dict]:
    query = state["query"]
    species = state.get("species")
    drug_terms = state.get("drug_terms") or []
    condition_terms = state.get("condition_terms") or []
    intent = state.get("query_intent") or "factual"
    try:
        chunks, report = await retrieve_graph(
            query,
            neo4j=neo4j,
            intent=intent,
            species_hint=species,
            drug_hints=drug_terms,
            condition_hints=condition_terms,
            limit=30,
        )
        return [_retrieved_chunk_to_dict(c) for c in chunks], {"graph": report.as_log()}
    except Exception as exc:  # noqa: BLE001
        logger.warning("hybrid graph arm failed: %s", exc)
        return [], {"graph_error": str(exc)[:200]}


async def hybrid_merge_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict:
    """Parallel vector + graph retrieve, merged via hybrid_ranker."""
    neo4j = await _resolve_neo4j_client(config)

    # Fan out in parallel — gather collects both regardless of which finishes
    # first. Each arm has its own try/except so a single failure degrades
    # to empty list + error_meta rather than bubbling here.
    vector_result, graph_result = await asyncio.gather(
        _vector_arm(state),
        _graph_arm(state, neo4j),
    )
    vector_chunks, vector_meta = vector_result
    graph_chunks_state, graph_meta = graph_result

    merged, source_map, report = merge_chunks(vector_chunks, graph_chunks_state)

    meta = {
        "species_hint": state.get("species"),
        "query_intent": state.get("query_intent"),
        "retrieval_strategy": "hybrid",
        "vector": {"k_returned": len(vector_chunks), **vector_meta},
        "graph": graph_meta.get("graph") if isinstance(graph_meta, dict) else None,
        "graph_error": graph_meta.get("graph_error") if isinstance(graph_meta, dict) else None,
        "hybrid": report.as_log(),
        "k_returned": len(merged),
    }
    logger.info(
        "hybrid_merge: vec=%d graph=%d → merged=%d (intersection=%d, intent=%s)",
        report.n_vector, report.n_graph, report.n_returned, report.n_intersection,
        state.get("query_intent"),
    )
    return {
        "chunks": merged,
        "graph_chunks": graph_chunks_state,
        "retrieval_meta": meta,
        "retrieval_source_map": source_map,
    }
