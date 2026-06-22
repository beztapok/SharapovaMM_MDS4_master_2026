"""Sprint 0 — Neo4jClient unit tests.

Mocks the neo4j AsyncDriver so we don't depend on a live Neo4j during
unit-test runs. Integration tests against real Neo4j live in
``tests/integration/test_graph_build_e2e.py`` (Sprint 2).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from vetdoc_agent.infrastructure.neo4j_client import (
    _SCHEMA_STATEMENTS,
    Neo4jClient,
    build_client_from_settings,
)


# ── Helpers ──────────────────────────────────────────────────────────────────


def _make_session_factory(execute_returns: list[dict] | None = None) -> tuple[MagicMock, list[tuple[str, dict]]]:
    """Build a fake driver/session that records every (cypher, params) call.

    Returns (mock_driver, captured_calls). ``execute_returns`` is the row
    list ``session.run`` should yield.
    """
    captured: list[tuple[str, dict]] = []

    async def _async_iter(rows: list[dict]):
        for row in rows:
            rec = MagicMock()
            rec.data = MagicMock(return_value=row)
            yield rec

    async def _run(cypher: str, params: dict):
        captured.append((cypher, dict(params)))
        result = MagicMock()
        result.__aiter__ = lambda self: _async_iter(execute_returns or [])
        return result

    session = MagicMock()
    session.run = AsyncMock(side_effect=_run)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)

    driver = MagicMock()
    driver.session = MagicMock(return_value=session)
    driver.verify_connectivity = AsyncMock(return_value=None)
    driver.close = AsyncMock(return_value=None)
    return driver, captured


# ── Tests ────────────────────────────────────────────────────────────────────


async def test_connect_and_close_idempotent(monkeypatch):
    """Multiple connect()/close() calls don't double-instantiate the driver."""
    driver, _ = _make_session_factory()
    monkeypatch.setattr(
        "vetdoc_agent.infrastructure.neo4j_client.AsyncGraphDatabase.driver",
        lambda *a, **kw: driver,
    )

    client = Neo4jClient("bolt://x", "u", "p")
    await client.connect()
    await client.connect()  # second call no-op
    assert driver.verify_connectivity.await_count == 1
    await client.close()
    await client.close()  # second close no-op
    assert driver.close.await_count == 1


async def test_execute_passes_params_through_driver_not_concat(monkeypatch):
    """Params must arrive as dict, NOT as string-interpolated body."""
    driver, captured = _make_session_factory(execute_returns=[{"n": 1}])
    monkeypatch.setattr(
        "vetdoc_agent.infrastructure.neo4j_client.AsyncGraphDatabase.driver",
        lambda *a, **kw: driver,
    )

    client = Neo4jClient("bolt://x", "u", "p")
    await client.connect()
    rows = await client.execute(
        "MATCH (d:Drug {name_en: $name}) RETURN d AS n",
        {"name": "amoxicillin'; DROP DATABASE neo4j --"},
    )

    assert rows == [{"n": 1}]
    assert len(captured) == 1
    cypher, params = captured[0]
    # The malicious string MUST stay in params, not be in the cypher body
    assert "DROP DATABASE" not in cypher
    assert params["name"] == "amoxicillin'; DROP DATABASE neo4j --"


async def test_execute_without_params_defaults_to_empty_dict(monkeypatch):
    driver, captured = _make_session_factory(execute_returns=[])
    monkeypatch.setattr(
        "vetdoc_agent.infrastructure.neo4j_client.AsyncGraphDatabase.driver",
        lambda *a, **kw: driver,
    )

    client = Neo4jClient("bolt://x", "u", "p")
    await client.connect()
    await client.execute("MATCH (n) RETURN n")

    _, params = captured[0]
    assert params == {}


async def test_session_requires_connect(monkeypatch):
    """Sessions can't be opened on a un-connected client."""
    client = Neo4jClient("bolt://x", "u", "p")
    with pytest.raises(RuntimeError, match="connect"):
        async with client.session():
            pass


async def test_health_returns_true_on_round_trip(monkeypatch):
    driver, _ = _make_session_factory(execute_returns=[{"ok": 1}])
    monkeypatch.setattr(
        "vetdoc_agent.infrastructure.neo4j_client.AsyncGraphDatabase.driver",
        lambda *a, **kw: driver,
    )
    client = Neo4jClient("bolt://x", "u", "p")
    await client.connect()
    assert await client.health() is True


async def test_health_returns_false_on_driver_missing():
    """Pre-connect health probe must be safe (returns False, no raise)."""
    client = Neo4jClient("bolt://x", "u", "p")
    assert await client.health() is False


async def test_health_returns_false_on_service_unavailable(monkeypatch):
    from neo4j.exceptions import ServiceUnavailable

    driver = MagicMock()
    session = MagicMock()
    session.run = AsyncMock(side_effect=ServiceUnavailable("down"))
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    driver.session = MagicMock(return_value=session)
    driver.verify_connectivity = AsyncMock(return_value=None)
    driver.close = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "vetdoc_agent.infrastructure.neo4j_client.AsyncGraphDatabase.driver",
        lambda *a, **kw: driver,
    )

    client = Neo4jClient("bolt://x", "u", "p")
    await client.connect()
    assert await client.health() is False


async def test_stats_returns_zeros_on_empty_graph(monkeypatch):
    driver, _ = _make_session_factory(execute_returns=[{"nodes": 0, "edges": 0}])
    monkeypatch.setattr(
        "vetdoc_agent.infrastructure.neo4j_client.AsyncGraphDatabase.driver",
        lambda *a, **kw: driver,
    )
    client = Neo4jClient("bolt://x", "u", "p")
    await client.connect()
    stats = await client.stats()
    assert stats == {"nodes": 0, "edges": 0}


async def test_stats_returns_counts_from_query(monkeypatch):
    driver, _ = _make_session_factory(execute_returns=[{"nodes": 42, "edges": 137}])
    monkeypatch.setattr(
        "vetdoc_agent.infrastructure.neo4j_client.AsyncGraphDatabase.driver",
        lambda *a, **kw: driver,
    )
    client = Neo4jClient("bolt://x", "u", "p")
    await client.connect()
    stats = await client.stats()
    assert stats == {"nodes": 42, "edges": 137}


async def test_ensure_constraints_applies_all_schema_statements(monkeypatch):
    driver, captured = _make_session_factory(execute_returns=[])
    monkeypatch.setattr(
        "vetdoc_agent.infrastructure.neo4j_client.AsyncGraphDatabase.driver",
        lambda *a, **kw: driver,
    )
    client = Neo4jClient("bolt://x", "u", "p")
    await client.connect()
    await client.ensure_constraints()

    applied_statements = [c[0] for c in captured]
    assert len(applied_statements) == len(_SCHEMA_STATEMENTS)
    # Constraints exist for each of 5 node labels
    assert any("Drug" in s and "IS UNIQUE" in s for s in applied_statements)
    assert any("Condition" in s and "IS UNIQUE" in s for s in applied_statements)
    assert any("Species" in s and "IS UNIQUE" in s for s in applied_statements)
    assert any("Topic" in s and "IS UNIQUE" in s for s in applied_statements)
    assert any("Chunk" in s and "IS UNIQUE" in s for s in applied_statements)


def test_schema_statements_are_idempotent_via_if_not_exists():
    """Every constraint/index statement must use 'IF NOT EXISTS' so that
    lifespan startup is idempotent across restarts (NFR-4)."""
    for stmt in _SCHEMA_STATEMENTS:
        assert "IF NOT EXISTS" in stmt, f"non-idempotent schema statement: {stmt}"


def test_build_client_from_settings_reads_env(monkeypatch):
    """Factory must pick up settings values, not hardcode defaults."""
    from vetdoc_agent.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("NEO4J_URI", "bolt://test:7687")
    monkeypatch.setenv("NEO4J_USER", "tester")
    monkeypatch.setenv("NEO4J_PASSWORD", "tpw")
    monkeypatch.setenv("NEO4J_DATABASE", "testdb")
    try:
        client = build_client_from_settings()
        assert client._uri == "bolt://test:7687"
        assert client._user == "tester"
        assert client._password == "tpw"
        assert client._database == "testdb"
    finally:
        get_settings.cache_clear()
