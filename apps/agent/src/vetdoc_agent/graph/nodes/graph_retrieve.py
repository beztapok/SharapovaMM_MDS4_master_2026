"""Phase 3 Sprint 3 — Graph retrieval LangGraph node.

Sibling of `retrieve_node` (Phase 2 vector MMR). Reads preprocess-fed
hints from state, calls `core/graph_retriever.retrieve_graph`, returns
the same JSON-serialisable shape so downstream nodes (generate,
validate) don't need to know whether chunks came from vector or graph.

Neo4j client plumbing — the node receives the client via LangGraph
``RunnableConfig.configurable.neo4j_client`` (set by api/stream + api/query
at invoke time). We deliberately do NOT stash the driver on AgentState
because PostgresSaver serialises state to JSON for checkpointing, and a
Neo4j driver handle is not serialisable.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.runnables import RunnableConfig

from vetdoc_agent.core.graph_retriever import retrieve_graph
from vetdoc_agent.graph.state import AgentState
from vetdoc_agent.infrastructure.neo4j_client import (
    Neo4jClient,
    build_client_from_settings,
)

logger = logging.getLogger(__name__)


def _chunk_to_dict(c) -> dict[str, Any]:
    """Same shape as retrieve_node._chunk_to_dict for downstream parity."""
    return {
        "chunk_id": c.chunk_id,
        "document": c.document,
        "metadata": c.metadata,
        "distance": c.distance,
        "pulled_as_master": c.pulled_as_master,
        "triggered_by_child": c.triggered_by_child,
    }


async def _resolve_neo4j_client(config: RunnableConfig) -> Neo4jClient:
    """Pull the lifespan-managed client off the config, or open an ad-hoc one.

    Production path: API handler stashes the lifespan client on
    ``configurable.neo4j_client`` at every invoke. Fallback path is used
    by smoke tests / one-off scripts that don't have a FastAPI lifespan.
    """
    configurable = config.get("configurable") if config else None
    client = configurable.get("neo4j_client") if isinstance(configurable, dict) else None
    if client is not None:
        return client

    logger.warning(
        "graph_retrieve_node: no Neo4j client in config.configurable — "
        "opening an ad-hoc connection (expected only in tests/scripts)"
    )
    client = build_client_from_settings()
    await client.connect()
    return client


async def graph_retrieve_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict:
    """Cypher-driven retrieval. No vector embedding step.

    Reads from state:
      query, species, drug_terms, query_intent

    Writes:
      chunks               — for downstream generate/validate (graph chunks
                              go into the same field as vector chunks; the
                              ``metadata.source == "graph"`` flag tracks origin)
      graph_chunks         — separate copy for Sprint 4 hybrid merge audit
      retrieval_meta       — adds graph entity match + Cypher summary
      retrieval_source_map — chunk_id → source markers (graph-only here;
                              Sprint 4 hybrid merge populates vector flags)
    """
    query = state["query"]
    species = state.get("species")
    drug_terms = state.get("drug_terms") or []
    condition_terms = state.get("condition_terms") or []
    intent = state.get("query_intent") or "factual"

    neo4j = await _resolve_neo4j_client(config)
    chunks, report = await retrieve_graph(
        query,
        neo4j=neo4j,
        intent=intent,
        species_hint=species,
        drug_hints=drug_terms,
        condition_hints=condition_terms,
        limit=30,
    )

    serialized = [_chunk_to_dict(c) for c in chunks]
    source_map = {c.chunk_id: {"vector": False, "graph": True} for c in chunks}
    meta = {
        "species_hint": species,
        "query_intent": intent,
        "retrieval_strategy": "graph",
        "graph": report.as_log(),
        "k_returned": len(chunks),
    }
    logger.info(
        "graph_retrieve: %d chunks (intent=%s, drugs=%s, conditions=%s, species=%s)",
        len(chunks), intent, report.matched_drugs, report.matched_conditions,
        report.matched_species,
    )
    return {
        "chunks": serialized,
        "graph_chunks": serialized,
        "retrieval_meta": meta,
        "retrieval_source_map": source_map,
    }
