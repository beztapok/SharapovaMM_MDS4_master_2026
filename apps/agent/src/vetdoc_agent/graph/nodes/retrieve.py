"""Retrieve node — MMR + hierarchy re-rank from Sprint 1.

LangGraph nodes need DB access — we open a fresh AsyncSession via the
agent's sessionmaker. Same pool as the API request, just borrowed for
the duration of this node.

Output: serializable `chunks` (list of dicts) so the state survives
PostgresSaver persistence in Sprint 6.
"""

from __future__ import annotations

import logging

from vetdoc_agent.core.preprocess import RETRIEVAL_CONFIG_BY_INTENT
from vetdoc_agent.core.retriever import retrieve
from vetdoc_agent.graph.state import AgentState
from vetdoc_agent.infrastructure.db.session import get_sessionmaker

logger = logging.getLogger(__name__)


def _chunk_to_dict(c) -> dict:
    """Serialize a RetrievedChunk for state storage."""
    return {
        "chunk_id": c.chunk_id,
        "document": c.document,
        "metadata": c.metadata,
        "distance": c.distance,
        "pulled_as_master": c.pulled_as_master,
        "triggered_by_child": c.triggered_by_child,
    }


async def retrieve_node(state: AgentState) -> dict:
    """Invoke the Sprint-1 retriever with preprocess hints + intent-tuned cfg."""
    query = state["query"]
    species = state.get("species")
    intent = state.get("query_intent") or "factual"
    cfg = RETRIEVAL_CONFIG_BY_INTENT.get(intent, RETRIEVAL_CONFIG_BY_INTENT["factual"])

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

    serialized = [_chunk_to_dict(c) for c in chunks]
    meta = {
        "species_hint": species,
        "query_intent": intent,
        "retrieval_strategy": "vector",  # Phase 3 Sprint 3 — paired with graph_retrieve_node
        "retrieval_cfg": cfg,
        "k_returned": len(chunks),
        "master_pulls_count": sum(1 for c in chunks if c.pulled_as_master),
    }
    logger.info(
        "retrieve: returned %d chunks (masters=%d, species=%s, intent=%s)",
        len(chunks), meta["master_pulls_count"], species, intent,
    )
    return {"chunks": serialized, "retrieval_meta": meta}
