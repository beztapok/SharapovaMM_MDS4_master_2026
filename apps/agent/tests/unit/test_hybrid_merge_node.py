"""Phase 3 Sprint 4 — hybrid_merge LangGraph node tests + routing matrix.

Mocks asyncio.gather operands (retrieve / retrieve_graph) so the node
runs without live Chroma / Neo4j. Covers:
  * Happy path: both arms return chunks → merge yields union
  * Graph-arm failure: vector-only result, no exception bubbles up
  * Vector-arm failure: graph-only result
  * Both fail: empty list (caller refuses with no_data)
  * route_after_preprocess decision matrix incl. hybrid_merge
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from vetdoc_agent.graph.edges import after_preprocess
from vetdoc_agent.graph.nodes.hybrid_merge import hybrid_merge_node


def _chunk(chunk_id: str, *, source: str, distance: float) -> dict:
    return {
        "chunk_id": chunk_id,
        "document": f"text for {chunk_id}",
        "metadata": {"source": source},
        "distance": distance,
        "pulled_as_master": False,
        "triggered_by_child": None,
    }


# ── Happy path ──────────────────────────────────────────────────────────────


async def test_hybrid_node_runs_both_arms_in_parallel_and_merges(monkeypatch):
    vector_called = False
    graph_called = False

    async def fake_vector(state):
        nonlocal vector_called
        vector_called = True
        return ([_chunk("v1", source="vector", distance=0.0)], {"retrieval_cfg": {}, "master_pulls_count": 0})

    async def fake_graph(state, neo4j):
        nonlocal graph_called
        graph_called = True
        return ([_chunk("g1", source="graph", distance=0.5)],
                {"graph": {"rows_returned": 1, "chunks_resolved": 1}})

    monkeypatch.setattr(
        "vetdoc_agent.graph.nodes.hybrid_merge._vector_arm", fake_vector,
    )
    monkeypatch.setattr(
        "vetdoc_agent.graph.nodes.hybrid_merge._graph_arm", fake_graph,
    )
    monkeypatch.setattr(
        "vetdoc_agent.graph.nodes.hybrid_merge._resolve_neo4j_client",
        AsyncMock(return_value="fake-client"),
    )

    state = {
        "query": "q",
        "species": "cat",
        "drug_terms": ["amox"],
        "query_intent": "multi_hop",
    }
    config = {"configurable": {"neo4j_client": "fake-client"}}
    out = await hybrid_merge_node(state, config)

    assert vector_called is True
    assert graph_called is True
    assert len(out["chunks"]) == 2
    cid_set = {c["chunk_id"] for c in out["chunks"]}
    assert cid_set == {"v1", "g1"}
    assert out["retrieval_meta"]["retrieval_strategy"] == "hybrid"
    # source_map carries provenance
    assert out["retrieval_source_map"]["v1"]["vector"] is True
    assert out["retrieval_source_map"]["g1"]["graph"] is True


async def test_hybrid_node_intersection_chunk_marked_both(monkeypatch):
    async def fake_vector(state):
        return ([_chunk("c1", source="vector", distance=0.0)], {})

    async def fake_graph(state, neo4j):
        return ([_chunk("c1", source="graph", distance=0.5)], {"graph": {}})

    monkeypatch.setattr("vetdoc_agent.graph.nodes.hybrid_merge._vector_arm", fake_vector)
    monkeypatch.setattr("vetdoc_agent.graph.nodes.hybrid_merge._graph_arm", fake_graph)
    monkeypatch.setattr(
        "vetdoc_agent.graph.nodes.hybrid_merge._resolve_neo4j_client",
        AsyncMock(return_value="fake-client"),
    )

    out = await hybrid_merge_node(
        {"query": "q", "query_intent": "multi_hop"},
        {"configurable": {}},
    )
    assert len(out["chunks"]) == 1
    assert out["chunks"][0]["metadata"]["source"] == "both"


# ── Fallback (NFR resilience) ────────────────────────────────────────────────


async def test_hybrid_node_continues_when_graph_arm_fails(monkeypatch):
    """Graph arm exception inside the arm helper → returns ([], {error: ...}).
    Hybrid still produces vector-only output, NO exception bubbles up."""
    async def fake_vector(state):
        return ([_chunk("v1", source="vector", distance=0.0)], {})

    async def fake_graph(state, neo4j):
        # Simulate the arm-helper's graceful-degrade contract.
        return ([], {"graph_error": "Neo4j connection lost"})

    monkeypatch.setattr("vetdoc_agent.graph.nodes.hybrid_merge._vector_arm", fake_vector)
    monkeypatch.setattr("vetdoc_agent.graph.nodes.hybrid_merge._graph_arm", fake_graph)
    monkeypatch.setattr(
        "vetdoc_agent.graph.nodes.hybrid_merge._resolve_neo4j_client",
        AsyncMock(return_value="fake-client"),
    )

    out = await hybrid_merge_node({"query": "q"}, {"configurable": {}})
    assert len(out["chunks"]) == 1
    assert out["chunks"][0]["chunk_id"] == "v1"
    assert out["retrieval_meta"]["graph_error"] == "Neo4j connection lost"


async def test_hybrid_node_continues_when_vector_arm_fails(monkeypatch):
    async def fake_vector(state):
        return ([], {"error": "Chroma down"})

    async def fake_graph(state, neo4j):
        return ([_chunk("g1", source="graph", distance=0.5)], {"graph": {}})

    monkeypatch.setattr("vetdoc_agent.graph.nodes.hybrid_merge._vector_arm", fake_vector)
    monkeypatch.setattr("vetdoc_agent.graph.nodes.hybrid_merge._graph_arm", fake_graph)
    monkeypatch.setattr(
        "vetdoc_agent.graph.nodes.hybrid_merge._resolve_neo4j_client",
        AsyncMock(return_value="fake-client"),
    )

    out = await hybrid_merge_node({"query": "q"}, {"configurable": {}})
    assert len(out["chunks"]) == 1
    assert out["chunks"][0]["chunk_id"] == "g1"


async def test_hybrid_node_returns_empty_when_both_arms_empty(monkeypatch):
    async def fake_vector(state):
        return ([], {})

    async def fake_graph(state, neo4j):
        return ([], {"graph": {}})

    monkeypatch.setattr("vetdoc_agent.graph.nodes.hybrid_merge._vector_arm", fake_vector)
    monkeypatch.setattr("vetdoc_agent.graph.nodes.hybrid_merge._graph_arm", fake_graph)
    monkeypatch.setattr(
        "vetdoc_agent.graph.nodes.hybrid_merge._resolve_neo4j_client",
        AsyncMock(return_value="fake-client"),
    )

    out = await hybrid_merge_node({"query": "q"}, {"configurable": {}})
    assert out["chunks"] == []
    # after_retrieve will then route to refusal_no_data


# ── Routing matrix (after_preprocess) ───────────────────────────────────────


def test_route_after_preprocess_explicit_hybrid():
    assert after_preprocess({"retrieval_mode": "hybrid"}) == "hybrid_merge"


def test_route_after_preprocess_explicit_vector_overrides_intent():
    """vector mode + multi_hop intent → still vector (explicit wins)."""
    assert (
        after_preprocess({"retrieval_mode": "vector", "query_intent": "multi_hop"})
        == "retrieve"
    )


def test_route_after_preprocess_explicit_graph_overrides_intent():
    assert (
        after_preprocess({"retrieval_mode": "graph", "query_intent": "factual"})
        == "graph_retrieve"
    )


def test_route_after_preprocess_auto_routes_multi_hop_to_hybrid():
    """Sprint 4 change: multi_hop intent now goes through hybrid_merge,
    not bare graph_retrieve (so we still get vector context)."""
    assert after_preprocess({"query_intent": "multi_hop"}) == "hybrid_merge"


def test_route_after_preprocess_auto_routes_list_to_hybrid():
    """Sprint 4 change: list-style intent also gets hybrid (graph signal
    helps cross-reference Phase 2 page-coalescing)."""
    assert after_preprocess({"query_intent": "list"}) == "hybrid_merge"


def test_route_after_preprocess_factual_default_is_vector():
    assert after_preprocess({"query_intent": "factual"}) == "retrieve"
    assert after_preprocess({"query_intent": "definitional"}) == "retrieve"
    assert after_preprocess({}) == "retrieve"


def test_route_after_preprocess_clarify_still_short_circuits():
    """Refusal-clarify wins over any retrieval routing."""
    assert (
        after_preprocess({
            "needs_clarification": True,
            "retrieval_mode": "hybrid",
            "query_intent": "multi_hop",
        })
        == "refusal_clarify"
    )
