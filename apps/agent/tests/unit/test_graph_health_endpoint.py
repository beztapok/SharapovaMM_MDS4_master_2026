"""Sprint 0 — /api/agent/graph/health endpoint unit tests.

Uses FastAPI TestClient WITHOUT lifespan (no real Neo4j needed). The
endpoint must gracefully handle two states:
  * Lifespan never ran → 200 with status='down', detail explaining why.
  * Lifespan ran, Neo4jClient mocked to return health()/stats() values.

Real-Neo4j integration test lives in tests/integration/ (Sprint 2).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from fastapi.testclient import TestClient


def test_graph_health_without_lifespan_returns_down():
    """TestClient(app) skips lifespan unless used as context manager.
    Endpoint must NOT raise; surface 'down' with detail.
    """
    from vetdoc_agent.main import app

    client = TestClient(app)
    resp = client.get("/api/agent/graph/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "down"
    assert body["neo4j"] == "down"
    assert body["nodes"] == 0
    assert body["edges"] == 0
    assert body["sprint"] == 0
    assert "detail" in body


def test_graph_health_with_healthy_empty_graph():
    """Neo4j up, graph empty → status='empty' (Sprint 0 state)."""
    from vetdoc_agent.main import app

    fake_neo4j = AsyncMock()
    fake_neo4j.health = AsyncMock(return_value=True)
    fake_neo4j.stats = AsyncMock(return_value={"nodes": 0, "edges": 0})

    with TestClient(app) as client:
        # Override app.state.neo4j after lifespan but before request
        client.app.state.neo4j = fake_neo4j
        resp = client.get("/api/agent/graph/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "empty"
    assert body["neo4j"] == "ok"
    assert body["nodes"] == 0


def test_graph_health_with_populated_graph():
    """Neo4j up, graph has nodes → status='ok'."""
    from vetdoc_agent.main import app

    fake_neo4j = AsyncMock()
    fake_neo4j.health = AsyncMock(return_value=True)
    fake_neo4j.stats = AsyncMock(return_value={"nodes": 87, "edges": 412})

    with TestClient(app) as client:
        client.app.state.neo4j = fake_neo4j
        resp = client.get("/api/agent/graph/health")
    body = resp.json()
    assert body["status"] == "ok"
    assert body["nodes"] == 87
    assert body["edges"] == 412


def test_graph_health_neo4j_down_surfaces_down_not_500():
    """Neo4j unreachable → status='down', NOT exception → 500."""
    from vetdoc_agent.main import app

    fake_neo4j = AsyncMock()
    fake_neo4j.health = AsyncMock(return_value=False)
    # stats won't be called when health is False

    with TestClient(app) as client:
        client.app.state.neo4j = fake_neo4j
        resp = client.get("/api/agent/graph/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "down"
    assert body["neo4j"] == "down"
    fake_neo4j.stats.assert_not_called()


def test_graph_health_endpoint_registered_in_openapi():
    """OpenAPI must include the new endpoint."""
    from vetdoc_agent.main import app

    routes = {r.path for r in app.routes}
    assert "/api/agent/graph/health" in routes


def test_last_build_returns_none_when_snapshot_dir_absent(monkeypatch, tmp_path):
    """No snapshot dir → ``last_build=None`` (not crash)."""
    from vetdoc_agent.api import graph_health

    monkeypatch.setattr(graph_health, "GRAPH_SNAPSHOT_DIR", tmp_path / "nonexistent")
    assert graph_health._last_build_timestamp() is None


def test_last_build_returns_none_when_dir_empty(monkeypatch, tmp_path):
    from vetdoc_agent.api import graph_health

    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    monkeypatch.setattr(graph_health, "GRAPH_SNAPSHOT_DIR", snapshot_dir)
    assert graph_health._last_build_timestamp() is None


def test_last_build_reads_latest_snapshot_finished_at(monkeypatch, tmp_path):
    """Multiple snapshots → pick lexicographically last; prefer ``finished_at``."""
    import json as _json

    from vetdoc_agent.api import graph_health

    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    (snapshot_dir / "2026-05-01T10:00:00.json").write_text(
        _json.dumps({"finished_at": "2026-05-01T10:02:14"})
    )
    (snapshot_dir / "2026-05-23T17:00:00.json").write_text(
        _json.dumps({"finished_at": "2026-05-23T17:00:42"})
    )
    monkeypatch.setattr(graph_health, "GRAPH_SNAPSHOT_DIR", snapshot_dir)
    assert graph_health._last_build_timestamp() == "2026-05-23T17:00:42"


def test_last_build_falls_back_to_filename_on_corrupt_json(monkeypatch, tmp_path):
    from vetdoc_agent.api import graph_health

    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    (snapshot_dir / "2026-05-23T17:00:00.json").write_text("not valid json {{{")
    monkeypatch.setattr(graph_health, "GRAPH_SNAPSHOT_DIR", snapshot_dir)
    # Corrupt file → log + return None (defensive, don't crash health)
    assert graph_health._last_build_timestamp() is None
