"""Phase 3 Sprint 2 — GraphRepository unit tests.

Mocks Neo4jClient so we test Cypher contract without a live Neo4j.
Real-DB integration tests live in ``tests/integration/`` (Sprint 2 Step 7).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from vetdoc_agent.infrastructure.graph_repository import GraphRepository


class _FakeClient:
    def __init__(self, exec_returns: list | None = None):
        self.calls: list[tuple[str, dict]] = []
        self._exec_returns = exec_returns or []
        self._call_idx = 0

    async def execute(self, cypher: str, params: dict | None = None) -> list[dict]:
        self.calls.append((cypher, dict(params or {})))
        # Pop pre-canned return values; default to []
        if self._call_idx < len(self._exec_returns):
            r = self._exec_returns[self._call_idx]
            self._call_idx += 1
            return r
        return []

    async def stats(self) -> dict[str, int]:
        return {"nodes": 0, "edges": 0}


@pytest.fixture
def fake_client():
    return _FakeClient()


@pytest.fixture
def repo(fake_client):
    return GraphRepository(fake_client)


# ── upsert_entity ────────────────────────────────────────────────────────────


async def test_upsert_entity_uses_correct_key_prop_per_label(fake_client, repo):
    await repo.upsert_entity("Drug", "amoxicillin", {"category": "antibiotic"})
    await repo.upsert_entity("Species", "cat", {})
    await repo.upsert_entity("Condition", "UTI", {})
    await repo.upsert_entity("Topic", "pharmacology", {})

    cyphers = [c[0] for c in fake_client.calls]
    assert any("MERGE (n:Drug {name_en: $key})" in c for c in cyphers)
    assert any("MERGE (n:Species {code: $key})" in c for c in cyphers)
    assert any("MERGE (n:Condition {name_en: $key})" in c for c in cyphers)
    assert any("MERGE (n:Topic {name: $key})" in c for c in cyphers)


async def test_upsert_entity_rejects_unknown_label(repo):
    with pytest.raises(ValueError, match="Unknown node label"):
        await repo.upsert_entity("Beverage", "tea", {})


async def test_upsert_entity_rejects_empty_key(repo):
    with pytest.raises(ValueError, match="Empty key_value"):
        await repo.upsert_entity("Drug", "", {})
    with pytest.raises(ValueError, match="Empty key_value"):
        await repo.upsert_entity("Drug", "   ", {})


async def test_upsert_entity_trims_whitespace(fake_client, repo):
    key = await repo.upsert_entity("Drug", "  amoxicillin  ", {})
    assert key == "amoxicillin"
    _, params = fake_client.calls[0]
    assert params["key"] == "amoxicillin"


async def test_upsert_entity_passes_props_through_params(fake_client, repo):
    await repo.upsert_entity("Drug", "amox", {"category": "antibiotic"})
    _, params = fake_client.calls[0]
    assert params["props"] == {"category": "antibiotic"}


# ── upsert_chunk ────────────────────────────────────────────────────────────


async def test_upsert_chunk_requires_chunk_id(repo):
    with pytest.raises(ValueError, match="chunk_id"):
        await repo.upsert_chunk({"document_id": "doc-A"})


async def test_upsert_chunk_strips_chunk_id_from_props_dict(fake_client, repo):
    """chunk_id is the MERGE key — must NOT appear in SET +=."""
    await repo.upsert_chunk({
        "chunk_id": "c1",
        "document_id": "doc-A",
        "page_start": 10,
    })
    _, params = fake_client.calls[0]
    assert params["chunk_id"] == "c1"
    assert "chunk_id" not in params["props"]
    assert params["props"]["document_id"] == "doc-A"


# ── upsert_mentioned_in ─────────────────────────────────────────────────────


async def test_upsert_mentioned_in_uses_correct_key_props(fake_client, repo):
    await repo.upsert_mentioned_in("Drug", "amox", "c1", {"mentioned_as": "indication"})
    cypher, params = fake_client.calls[0]
    assert "MATCH (e:Drug {name_en: $ekey})" in cypher
    assert "MATCH" in cypher and "(c:Chunk {chunk_id: $cid})" in cypher
    assert "MERGE (e)-[r:MENTIONED_IN]->(c)" in cypher
    assert params["ekey"] == "amox"
    assert params["cid"] == "c1"
    assert params["props"]["mentioned_as"] == "indication"


async def test_upsert_mentioned_in_rejects_chunk_as_endpoint(repo):
    """Can't MENTIONED_IN from Chunk → Chunk."""
    with pytest.raises(ValueError):
        await repo.upsert_mentioned_in("Chunk", "c1", "c2", {})


async def test_upsert_mentioned_in_rejects_unknown_label(repo):
    with pytest.raises(ValueError):
        await repo.upsert_mentioned_in("Beverage", "x", "c1", {})


# ── upsert_relation ─────────────────────────────────────────────────────────


async def test_upsert_relation_uppercases_relation_type(fake_client, repo):
    """Cypher relationship-type token convention: UPPER_SNAKE_CASE."""
    await repo.upsert_relation(
        from_label="Drug", from_key="amox",
        relation="indicated_for",
        to_label="Condition", to_key="UTI",
        edge_props={},
        source_doc_id="doc-A", source_chunk_id="c1",
    )
    cypher, _ = fake_client.calls[0]
    assert "[r:INDICATED_FOR" in cypher
    assert "indicated_for" not in cypher  # only uppercase


async def test_upsert_relation_rejects_unsafe_relation_token(repo):
    """Defensive: caller passes a token with shell chars → reject."""
    with pytest.raises(ValueError, match="Unsafe relation type"):
        await repo.upsert_relation(
            from_label="Drug", from_key="x",
            relation="some;DROP TABLE",
            to_label="Condition", to_key="y",
            edge_props={},
            source_doc_id="d", source_chunk_id="c",
        )


async def test_upsert_relation_rejects_chunk_endpoint(repo):
    with pytest.raises(ValueError):
        await repo.upsert_relation(
            from_label="Chunk", from_key="c1",
            relation="indicated_for",
            to_label="Condition", to_key="UTI",
            edge_props={},
            source_doc_id="d", source_chunk_id="c1",
        )


async def test_upsert_relation_composite_key_includes_source_chunk_id(fake_client, repo):
    """spec.md §FR-8 multi-source preservation: MERGE composite key MUST
    include source_doc_id + source_chunk_id so two sources of the same
    relation don't collapse into one edge."""
    await repo.upsert_relation(
        from_label="Drug", from_key="amox",
        relation="indicated_for",
        to_label="Condition", to_key="UTI",
        edge_props={},
        source_doc_id="doc-A", source_chunk_id="c1",
    )
    cypher, params = fake_client.calls[0]
    assert "source_doc_id: $source_doc_id" in cypher
    assert "source_chunk_id: $source_chunk_id" in cypher
    assert params["source_doc_id"] == "doc-A"
    assert params["source_chunk_id"] == "c1"


async def test_upsert_relation_passes_edge_props_through_params(fake_client, repo):
    """Lifecycle hooks (published_year etc.) MUST be parameterized, not concat."""
    await repo.upsert_relation(
        from_label="Drug", from_key="amox",
        relation="indicated_for",
        to_label="Condition", to_key="UTI",
        edge_props={"published_year": 2018, "edition": "8th"},
        source_doc_id="d", source_chunk_id="c",
    )
    cypher, params = fake_client.calls[0]
    # values NOT in cypher body
    assert "2018" not in cypher
    assert "8th" not in cypher
    assert params["props"]["published_year"] == 2018
    assert params["props"]["edition"] == "8th"


# ── stats / maintenance ─────────────────────────────────────────────────────


async def test_clear_all_runs_detach_delete(fake_client, repo):
    await repo.clear_all()
    cypher, _ = fake_client.calls[0]
    assert "DETACH DELETE" in cypher
    assert "MATCH (n)" in cypher


async def test_stats_by_label_queries_each_label():
    fake = _FakeClient(exec_returns=[[{"n": 5}], [{"n": 3}], [{"n": 7}], [{"n": 2}], [{"n": 370}]])
    repo = GraphRepository(fake)
    stats = await repo.stats_by_label()
    # All five labels must be queried
    assert set(stats.keys()) == {"Drug", "Condition", "Species", "Topic", "Chunk"}
    assert sum(stats.values()) == 5 + 3 + 7 + 2 + 370


async def test_edges_by_type_query_uses_type_function():
    fake = _FakeClient(exec_returns=[[
        {"t": "MENTIONED_IN", "n": 800},
        {"t": "INDICATED_FOR", "n": 150},
    ]])
    repo = GraphRepository(fake)
    out = await repo.edges_by_type()
    assert out == {"MENTIONED_IN": 800, "INDICATED_FOR": 150}
    cypher, _ = fake.calls[0]
    assert "type(r)" in cypher
