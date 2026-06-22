"""Sprint 0: Phase 3 knowledge graph health endpoint.

Separate from ``/api/agent/health`` (Phase 2 service-wide readiness) so
that callers can probe ``GET /api/agent/graph/health`` cheaply without
walking Postgres / Chroma / Bedrock. Used by ``make graph-health``
Makefile target and by the diploma defence demo to confirm the graph
exists before running Cypher queries.

Response shape (stable across sprints):

  {
    "status": "ok" | "down" | "empty",
    "neo4j": "ok" | "down",
    "nodes": int,                       # 0 when empty / down
    "edges": int,                       # 0 when empty / down
    "last_build": null | "iso8601",     # populated by Sprint 2 graph builder
    "sprint": 0                         # bumped each sprint that touches this endpoint
  }

* ``status=ok``      — Neo4j healthy AND graph has at least one node.
* ``status=empty``   — Neo4j healthy but graph not yet built (Sprint 0 state).
* ``status=down``    — Neo4j unreachable.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

logger = logging.getLogger(__name__)
router = APIRouter(tags=["graph"])


GRAPH_SNAPSHOT_DIR = Path("/app/data/graph_snapshots")


def _last_build_timestamp() -> str | None:
    """Return ISO8601 timestamp of the most recent graph snapshot, or None.

    Sprint 2 writes ``data/graph_snapshots/{iso8601}.json`` per build. The
    snapshot dir is bind-mounted; absence means no build yet.
    """
    if not GRAPH_SNAPSHOT_DIR.exists():
        return None
    snapshots = sorted(GRAPH_SNAPSHOT_DIR.glob("*.json"))
    if not snapshots:
        return None
    # Filename IS the timestamp (Sprint 2 contract). Prefer reading the
    # file metadata so we surface the actual build_finished_at, not the
    # filename which is build_started_at.
    try:
        last = snapshots[-1]
        data = json.loads(last.read_text())
        return data.get("finished_at") or last.stem
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to read graph snapshot %s: %s", snapshots[-1], exc)
        return None


@router.get("/graph/health")
async def graph_health(request: Request) -> dict[str, Any]:
    """Sprint 0 baseline graph health.

    ``request.app.state.neo4j`` is the ``Neo4jClient`` provisioned in
    ``main.py`` lifespan. The endpoint never raises — surfaces degraded
    state as ``status`` field so monitoring can distinguish "down" from
    "ok but empty".
    """
    client = getattr(request.app.state, "neo4j", None)
    if client is None:
        # Lifespan didn't run (TestClient without `with TestClient(app)`)
        return {
            "status": "down",
            "neo4j": "down",
            "nodes": 0,
            "edges": 0,
            "last_build": None,
            "sprint": 0,
            "detail": "Neo4j client not initialised in app.state",
        }

    alive = await client.health()
    if not alive:
        return {
            "status": "down",
            "neo4j": "down",
            "nodes": 0,
            "edges": 0,
            "last_build": _last_build_timestamp(),
            "sprint": 0,
        }

    stats = await client.stats()
    last_build = _last_build_timestamp()
    status = "ok" if stats["nodes"] > 0 else "empty"
    return {
        "status": status,
        "neo4j": "ok",
        "nodes": stats["nodes"],
        "edges": stats["edges"],
        "last_build": last_build,
        "sprint": 0,
    }
