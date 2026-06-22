"""Phase 3 Sprint 6 — /api/agent/graph/stats endpoint.

Defence-demo helper: surfaces nodes-by-label, edges-by-type, top entities
so reviewers can poke the graph from a single endpoint without dropping
into ``cypher-shell``.

Tests mock ``Neo4jClient`` so no live Neo4j is required for unit pass.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from fastapi.testclient import TestClient


def test_graph_stats_endpoint_registered_in_openapi():
    from vetdoc_agent.main import app

    routes = {r.path for r in app.routes}
    assert "/api/agent/graph/stats" in routes


def test_graph_stats_returns_per_label_counts_and_per_type_edges():
    """spec.md §FR-2 + plan.md §3.1 — stats endpoint exposes the
    structure for the diploma demo + /chat/logs UI debug."""
    from vetdoc_agent.main import app

    fake_neo4j = AsyncMock()
    fake_neo4j.execute = AsyncMock(return_value=[])

    fake_repo = AsyncMock()
    fake_repo.stats = AsyncMock(return_value={"nodes": 565, "edges": 1391})
    fake_repo.stats_by_label = AsyncMock(return_value={
        "Drug": 23, "Condition": 156, "Species": 16, "Topic": 0, "Chunk": 370,
    })
    fake_repo.edges_by_type = AsyncMock(return_value={
        "MENTIONED_IN": 1054,
        "INDICATED_FOR": 69,
        "DOSED_FOR_SPECIES": 30,
    })

    with TestClient(app) as client:
        client.app.state.neo4j = fake_neo4j
        client.app.state.graph_repository = fake_repo
        resp = client.get("/api/agent/graph/stats")

    assert resp.status_code == 200
    body = resp.json()
    assert body["totals"]["nodes"] == 565
    assert body["totals"]["edges"] == 1391
    assert body["nodes_by_label"]["Drug"] == 23
    assert body["nodes_by_label"]["Chunk"] == 370
    assert body["edges_by_type"]["MENTIONED_IN"] == 1054
    assert body["edges_by_type"]["INDICATED_FOR"] == 69


def test_graph_stats_returns_503_when_neo4j_down():
    """If Neo4jClient isn't on app.state, the endpoint must NOT 500 —
    it returns a clear 503 so /chat UI can show "graph unavailable"."""
    from vetdoc_agent.main import app

    with TestClient(app) as client:
        # Explicitly remove BOTH neo4j AND any cached graph_repository
        # from prior tests to simulate lifespan failure.
        for attr in ("neo4j", "graph_repository"):
            if hasattr(client.app.state, attr):
                delattr(client.app.state, attr)
        resp = client.get("/api/agent/graph/stats")
    assert resp.status_code == 503
    assert "detail" in resp.json()


def test_graph_stats_returns_zero_counts_when_graph_empty():
    """Sprint 0 → fresh Neo4j → empty graph. Endpoint must return
    structured zeros, not 404 / error."""
    from vetdoc_agent.main import app

    fake_neo4j = AsyncMock()
    fake_repo = AsyncMock()
    fake_repo.stats = AsyncMock(return_value={"nodes": 0, "edges": 0})
    fake_repo.stats_by_label = AsyncMock(return_value={
        "Drug": 0, "Condition": 0, "Species": 0, "Topic": 0, "Chunk": 0,
    })
    fake_repo.edges_by_type = AsyncMock(return_value={})

    with TestClient(app) as client:
        client.app.state.neo4j = fake_neo4j
        client.app.state.graph_repository = fake_repo
        resp = client.get("/api/agent/graph/stats")
    assert resp.status_code == 200
    body = resp.json()
    assert body["totals"]["nodes"] == 0
    assert body["totals"]["edges"] == 0
    assert body["edges_by_type"] == {}
