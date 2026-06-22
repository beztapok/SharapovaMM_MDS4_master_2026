"""Phase 3 Sprint 6 — /api/agent/graph/stats endpoint.

Defence-demo + /chat/logs debug helper. Surfaces the Neo4j knowledge
graph topology in one HTTP call so reviewers don't need to
``cypher-shell`` to confirm the graph is populated.

Response shape:

  {
    "totals": {"nodes": N, "edges": M},
    "nodes_by_label": {"Drug": ..., "Condition": ..., "Species": ...,
                       "Topic": ..., "Chunk": ...},
    "edges_by_type":  {"MENTIONED_IN": ..., "INDICATED_FOR": ..., ...}
  }

Errors:
  503 — Neo4j client not present on app.state (lifespan failed / tests
        without lifespan). The endpoint never raises — degraded states
        surface as 503 so the UI can show "graph unavailable".
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from vetdoc_agent.infrastructure.graph_repository import GraphRepository

logger = logging.getLogger(__name__)
router = APIRouter(tags=["graph"])


def _get_repo(request: Request) -> GraphRepository:
    """Pull or lazily create the GraphRepository wrapper from app.state.

    Lifespan installs a fresh ``GraphRepository(client)`` on
    ``app.state.graph_repository`` so we don't re-instantiate on every
    request. Tests may pre-populate it; otherwise we lazy-construct.
    """
    repo = getattr(request.app.state, "graph_repository", None)
    if repo is not None:
        return repo
    client = getattr(request.app.state, "neo4j", None)
    if client is None:
        raise HTTPException(status_code=503, detail="Neo4j unavailable (lifespan not initialised)")
    repo = GraphRepository(client)
    request.app.state.graph_repository = repo
    return repo


@router.get("/graph/stats")
async def graph_stats(request: Request) -> dict[str, Any]:
    """Return aggregate counts across the Phase 3 knowledge graph."""
    repo = _get_repo(request)
    try:
        totals = await repo.stats()
        nodes_by_label = await repo.stats_by_label()
        edges_by_type = await repo.edges_by_type()
    except Exception as exc:  # noqa: BLE001
        logger.warning("graph_stats query failed: %s", exc)
        raise HTTPException(status_code=503, detail=f"Neo4j query failed: {exc}") from exc

    return {
        "totals": totals,
        "nodes_by_label": nodes_by_label,
        "edges_by_type": edges_by_type,
    }
