"""Phase 3 Sprint 3 — graph_retrieve LangGraph node + retriever unit tests.

Mocks Neo4jClient + Chroma collection so we don't depend on live infra.
Verifies:
  * resolve_entities normalizes species through taxonomy
  * empty entities → empty result without crashing
  * Chroma chunk resolution drops chunk_ids missing in Chroma
  * node passes neo4j client through RunnableConfig.configurable
  * route_after_preprocess decision matrix per (mode, intent)
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from vetdoc_agent.core.graph_query_builder import MatchedEntities
from vetdoc_agent.core.graph_retriever import (
    _meaningful_tokens,
    _score_to_distance,
    resolve_entities,
    retrieve_graph,
)
from vetdoc_agent.graph.edges import after_preprocess
from vetdoc_agent.graph.nodes.graph_retrieve import graph_retrieve_node


# ── pure helpers ────────────────────────────────────────────────────────────


def test_meaningful_tokens_drops_stopwords_and_short():
    out = _meaningful_tokens("can i give amoxicillin to a cat with uti?")
    assert "amoxicillin" in out
    assert "cat" in out
    assert "uti" in out
    assert "to" not in out          # stopword
    assert "i" not in out           # too short
    assert "a" not in out           # too short + stopword


def test_score_to_distance_monotonic_descending():
    assert _score_to_distance(0) == 1.0
    assert _score_to_distance(1) > _score_to_distance(2)
    assert _score_to_distance(2) > _score_to_distance(5)
    assert _score_to_distance(10) < _score_to_distance(1)


# ── resolve_entities ────────────────────────────────────────────────────────


async def test_resolve_entities_uses_preprocess_anchors_first():
    fake_neo4j = MagicMock()
    fake_neo4j.execute = AsyncMock(return_value=[])

    e = await resolve_entities(
        "доза амоксицилину для кота",
        neo4j=fake_neo4j,
        species_hint="cat",
        drug_hints=["amoxicillin"],
    )
    assert "cat" in e.species
    assert "amoxicillin" in e.drugs


async def test_resolve_entities_normalizes_raw_species_via_taxonomy():
    fake_neo4j = MagicMock()
    fake_neo4j.execute = AsyncMock(return_value=[])
    e = await resolve_entities(
        "доза для кота",
        neo4j=fake_neo4j,
        species_hint="кіт",
        drug_hints=None,
    )
    assert "cat" in e.species


async def test_resolve_entities_drops_unknown_species_hint():
    fake_neo4j = MagicMock()
    fake_neo4j.execute = AsyncMock(return_value=[])
    e = await resolve_entities(
        "treatment for X",
        neo4j=fake_neo4j,
        species_hint="tribble",
    )
    assert e.species == []


async def test_resolve_entities_supplements_from_graph_scan():
    """Neo4j returns extra entities found via substring scan."""
    fake_neo4j = MagicMock()
    fake_neo4j.execute = AsyncMock(side_effect=[
        [{"name": "praziquantel"}],     # drugs scan
        [{"name": "tapeworm infection"}],  # conditions scan
    ])
    e = await resolve_entities(
        "praziquantel treats tapeworm infection in cats",
        neo4j=fake_neo4j,
    )
    assert "praziquantel" in e.drugs
    assert "tapeworm infection" in e.conditions
    assert "cat" in e.species


async def test_resolve_entities_empty_query_returns_empty():
    fake_neo4j = MagicMock()
    e = await resolve_entities("", neo4j=fake_neo4j)
    assert e.empty()
    fake_neo4j.execute.assert_not_called()


async def test_resolve_entities_handles_neo4j_failure_gracefully():
    fake_neo4j = MagicMock()
    fake_neo4j.execute = AsyncMock(side_effect=Exception("connection lost"))
    e = await resolve_entities(
        "amoxicillin",
        neo4j=fake_neo4j,
        drug_hints=["amoxicillin"],
    )
    # Preprocess anchor survives Cypher failure
    assert "amoxicillin" in e.drugs


# ── retrieve_graph orchestrator ─────────────────────────────────────────────


async def test_retrieve_graph_empty_entities_returns_empty(monkeypatch):
    fake_neo4j = MagicMock()
    fake_neo4j.execute = AsyncMock(return_value=[])
    chunks, report = await retrieve_graph(
        "",
        neo4j=fake_neo4j,
        intent="factual",
    )
    assert chunks == []
    assert report.rows_returned == 0
    assert report.chunks_resolved == 0


async def test_retrieve_graph_resolves_chunk_ids_to_chroma(monkeypatch):
    fake_neo4j = MagicMock()
    # First two calls: drugs scan + conditions scan during resolve_entities
    # Then the actual entity-to-chunks query
    fake_neo4j.execute = AsyncMock(side_effect=[
        [],  # drugs scan
        [],  # conditions scan
        [   # entity_to_chunks_query result
            {"chunk_id": "c1", "anchor_hits": 3,
             "document_id": "d1", "document_title": "doc",
             "page_start": 10, "page_end": 10,
             "heading_path_last": "h", "published_year": 2020},
        ],
    ])

    fake_collection = MagicMock()
    fake_collection.get = MagicMock(return_value={
        "ids": ["c1"],
        "documents": ["chunk c1 text"],
        "metadatas": [{"content_type": "text", "validation_status": "approved"}],
    })
    monkeypatch.setattr(
        "vetdoc_agent.core.graph_retriever.get_chroma_collection",
        lambda: fake_collection,
    )

    chunks, report = await retrieve_graph(
        "amoxicillin for cat",
        neo4j=fake_neo4j,
        intent="factual",
        species_hint="cat",
        drug_hints=["amoxicillin"],
    )
    assert len(chunks) == 1
    assert chunks[0].chunk_id == "c1"
    assert chunks[0].document == "chunk c1 text"
    assert chunks[0].metadata["source"] == "graph"
    assert chunks[0].metadata["graph_anchor_hits"] == 3
    assert report.rows_returned == 1
    assert report.chunks_resolved == 1
    assert report.chunks_dropped_missing_in_chroma == 0


async def test_retrieve_graph_drops_chunk_ids_missing_in_chroma(monkeypatch):
    fake_neo4j = MagicMock()
    # anchor_hits=2 — clears Sprint 5 Iteration-3 min_anchor_hits filter
    # so this test isolates the "missing in Chroma" drop path.
    fake_neo4j.execute = AsyncMock(side_effect=[
        [], [],  # resolve_entities Cypher scans
        [
            {"chunk_id": "c1", "anchor_hits": 2, "document_id": "d", "document_title": "",
             "page_start": 0, "page_end": 0, "heading_path_last": "", "published_year": None},
            {"chunk_id": "c2_missing", "anchor_hits": 2, "document_id": "d", "document_title": "",
             "page_start": 0, "page_end": 0, "heading_path_last": "", "published_year": None},
        ],
    ])
    fake_collection = MagicMock()
    fake_collection.get = MagicMock(return_value={
        "ids": ["c1"],   # only c1 — c2_missing dropped
        "documents": ["t1"],
        "metadatas": [{}],
    })
    monkeypatch.setattr(
        "vetdoc_agent.core.graph_retriever.get_chroma_collection",
        lambda: fake_collection,
    )

    chunks, report = await retrieve_graph(
        "amoxicillin", neo4j=fake_neo4j,
        intent="factual", drug_hints=["amoxicillin"],
    )
    assert len(chunks) == 1
    assert report.chunks_dropped_missing_in_chroma == 1


async def test_retrieve_graph_drops_chunks_below_min_anchor_hits(monkeypatch):
    """Sprint 5 Iteration-3: chunks with anchor_hits < min_anchor_hits
    are dropped as 'weak signal' noise."""
    fake_neo4j = MagicMock()
    fake_neo4j.execute = AsyncMock(side_effect=[
        [], [],
        [
            {"chunk_id": "c1", "anchor_hits": 1, "document_id": "d", "document_title": "",
             "page_start": 0, "page_end": 0, "heading_path_last": "", "published_year": None},
            {"chunk_id": "c2", "anchor_hits": 3, "document_id": "d", "document_title": "",
             "page_start": 0, "page_end": 0, "heading_path_last": "", "published_year": None},
        ],
    ])
    fake_collection = MagicMock()
    fake_collection.get = MagicMock(return_value={
        "ids": ["c1", "c2"],
        "documents": ["t1", "t2"],
        "metadatas": [{}, {}],
    })
    monkeypatch.setattr(
        "vetdoc_agent.core.graph_retriever.get_chroma_collection",
        lambda: fake_collection,
    )

    # Default min_anchor_hits=2 → c1 dropped (hits=1), c2 kept (hits=3).
    chunks, _ = await retrieve_graph(
        "amoxicillin", neo4j=fake_neo4j,
        intent="factual", drug_hints=["amoxicillin"],
    )
    assert [c.chunk_id for c in chunks] == ["c2"]

    # Override to 1 → both kept.
    fake_neo4j.execute = AsyncMock(side_effect=[
        [], [],
        [
            {"chunk_id": "c1", "anchor_hits": 1, "document_id": "d", "document_title": "",
             "page_start": 0, "page_end": 0, "heading_path_last": "", "published_year": None},
            {"chunk_id": "c2", "anchor_hits": 3, "document_id": "d", "document_title": "",
             "page_start": 0, "page_end": 0, "heading_path_last": "", "published_year": None},
        ],
    ])
    chunks, _ = await retrieve_graph(
        "amoxicillin", neo4j=fake_neo4j,
        intent="factual", drug_hints=["amoxicillin"], min_anchor_hits=1,
    )
    assert sorted(c.chunk_id for c in chunks) == ["c1", "c2"]


async def test_retrieve_graph_cypher_failure_returns_empty(monkeypatch):
    """Neo4j failure during the main query → no chunks, no exception."""
    fake_neo4j = MagicMock()
    fake_neo4j.execute = AsyncMock(side_effect=[
        [], [],  # resolve_entities Cypher scans succeed
        Exception("cypher failed"),  # main query fails
    ])
    chunks, report = await retrieve_graph(
        "amoxicillin",
        neo4j=fake_neo4j,
        intent="factual",
        drug_hints=["amoxicillin"],
    )
    assert chunks == []
    assert report.rows_returned == 0


# ── LangGraph node ──────────────────────────────────────────────────────────


async def test_graph_retrieve_node_pulls_client_from_config(monkeypatch):
    fake_neo4j = MagicMock()
    fake_neo4j.execute = AsyncMock(return_value=[])
    monkeypatch.setattr(
        "vetdoc_agent.graph.nodes.graph_retrieve.retrieve_graph",
        AsyncMock(return_value=([], MagicMock(
            as_log=MagicMock(return_value={"cypher": None, "rows_returned": 0}),
            matched_drugs=[], matched_conditions=[], matched_species=[],
        ))),
    )

    state = {
        "query": "amoxicillin for cat",
        "species": "cat",
        "drug_terms": ["amoxicillin"],
        "query_intent": "factual",
    }
    config = {"configurable": {"neo4j_client": fake_neo4j}}
    out = await graph_retrieve_node(state, config)
    assert "chunks" in out
    assert "graph_chunks" in out
    assert "retrieval_meta" in out
    assert out["retrieval_meta"]["retrieval_strategy"] == "graph"


# ── after_preprocess routing matrix ─────────────────────────────────────────


def test_route_after_preprocess_needs_clarification_short_circuits():
    assert after_preprocess({"needs_clarification": True}) == "refusal_clarify"


def test_route_after_preprocess_explicit_graph_mode():
    assert after_preprocess({"retrieval_mode": "graph"}) == "graph_retrieve"


def test_route_after_preprocess_explicit_vector_mode():
    assert after_preprocess({"retrieval_mode": "vector", "query_intent": "multi_hop"}) == "retrieve"


def test_route_after_preprocess_hybrid_mode_routes_to_hybrid_merge():
    # Sprint 4: explicit hybrid mode → hybrid_merge node (parallel
    # fan-out of vector + graph + ranker).
    assert after_preprocess({"retrieval_mode": "hybrid"}) == "hybrid_merge"


def test_route_after_preprocess_auto_routes_multi_hop_intent_to_hybrid():
    # Sprint 4: multi_hop intent goes through hybrid_merge so we get both
    # vector context AND graph multi-hop reasoning. Sprint 3 routed to
    # bare graph_retrieve; Sprint 4 superseded that.
    assert after_preprocess({"query_intent": "multi_hop"}) == "hybrid_merge"


def test_route_after_preprocess_factual_default_is_vector():
    # factual / definitional default to Phase 2 vector MMR. list/multi_hop
    # auto-route to hybrid; see test_hybrid_merge_node.py for those rows.
    assert after_preprocess({}) == "retrieve"
    assert after_preprocess({"query_intent": "factual"}) == "retrieve"
    assert after_preprocess({"query_intent": "definitional"}) == "retrieve"


def test_route_after_preprocess_condition_plus_anchor_routes_to_hybrid():
    # Factual disease query ("схема при токсокарозі для собаки") resolves a
    # Condition anchor + a species anchor → ≥2 graph anchors → hybrid_merge,
    # so the graph arm actually contributes (and vector stays as safety net).
    assert (
        after_preprocess(
            {"query_intent": "factual", "condition_terms": ["toxocariasis"], "species": "dog"}
        )
        == "hybrid_merge"
    )
    assert (
        after_preprocess(
            {"query_intent": "factual", "condition_terms": ["dirofilariasis"], "drug_terms": ["ivermectin"]}
        )
        == "hybrid_merge"
    )


def test_route_after_preprocess_condition_alone_stays_vector():
    # A lone Condition anchor (no species/drug) can't clear min_anchor_hits=2,
    # so routing to hybrid would only add cost — stay vector-only.
    assert (
        after_preprocess({"query_intent": "factual", "condition_terms": ["toxocariasis"]})
        == "retrieve"
    )
