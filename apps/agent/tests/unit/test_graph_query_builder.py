"""Phase 3 Sprint 3 — Cypher query builder unit tests.

Critical contracts:
  * Param-safety: user values flow through $name, never concat into body.
  * Empty entities → None (caller short-circuits, never runs a query).
  * multi_hop fallback: missing Drug OR missing Condition+Species → 1-hop.
  * Relation-type whitelist comes from closed RELATION_TYPES enum.
"""

from __future__ import annotations

from vetdoc.domain.taxonomy import RELATION_TYPES
from vetdoc_agent.core.graph_query_builder import (
    GraphQuery,
    MatchedEntities,
    entity_to_chunks_query,
    multi_hop_query,
    select_query,
)


# ── MatchedEntities ──────────────────────────────────────────────────────────


def test_matched_entities_total_and_empty():
    e = MatchedEntities()
    assert e.empty() is True
    assert e.total() == 0
    e.drugs = ["x"]
    assert e.total() == 1
    assert e.empty() is False


# ── entity_to_chunks_query ───────────────────────────────────────────────────


def test_entity_to_chunks_query_returns_none_for_empty():
    assert entity_to_chunks_query(MatchedEntities()) is None


def test_entity_to_chunks_query_returns_cypher_when_entities_present():
    q = entity_to_chunks_query(
        MatchedEntities(drugs=["amoxicillin"], conditions=["UTI"]),
    )
    assert q is not None
    assert isinstance(q, GraphQuery)
    assert "MENTIONED_IN" in q.cypher
    assert "$drugs" in q.cypher
    assert "$conditions" in q.cypher
    assert "$species" in q.cypher
    assert "$limit" in q.cypher


def test_entity_to_chunks_query_params_carry_values_not_cypher_body():
    """Critical: NFR-6 — user values in $params, NOT concatenated into cypher."""
    injection_attempt = "amoxicillin'; DROP DATABASE neo4j; //"
    q = entity_to_chunks_query(
        MatchedEntities(drugs=[injection_attempt]),
    )
    assert q is not None
    assert "DROP DATABASE" not in q.cypher
    assert q.params["drugs"] == [injection_attempt]


def test_entity_to_chunks_query_uses_correct_key_props():
    """Drug+Condition match by name_en; Species by code."""
    q = entity_to_chunks_query(MatchedEntities(species=["cat"]))
    assert q is not None
    assert "e.name_en IN $drugs" in q.cypher
    assert "e.name_en IN $conditions" in q.cypher
    assert "e.code    IN $species" in q.cypher


def test_entity_to_chunks_query_orders_by_anchor_hits():
    q = entity_to_chunks_query(MatchedEntities(drugs=["x"]))
    assert q is not None
    assert "anchor_hits" in q.cypher
    assert "ORDER BY anchor_hits DESC" in q.cypher


def test_entity_to_chunks_query_respects_limit():
    q = entity_to_chunks_query(MatchedEntities(drugs=["x"]), limit=5)
    assert q is not None
    assert q.params["limit"] == 5


# ── multi_hop_query ──────────────────────────────────────────────────────────


def test_multi_hop_query_returns_none_for_empty():
    assert multi_hop_query(MatchedEntities()) is None


def test_multi_hop_query_returns_none_if_only_drug():
    """Multi-hop precondition: needs Drug AND (Condition OR Species)."""
    assert multi_hop_query(MatchedEntities(drugs=["amoxicillin"])) is None


def test_multi_hop_query_returns_none_if_only_condition():
    assert multi_hop_query(MatchedEntities(conditions=["UTI"])) is None


def test_multi_hop_query_returns_cypher_for_drug_plus_condition():
    q = multi_hop_query(MatchedEntities(drugs=["amoxicillin"], conditions=["UTI"]))
    assert q is not None
    assert "(d:Drug)-[r:" in q.cypher
    # Whitelist: every relation type from the closed enum appears in the pattern.
    for rt in RELATION_TYPES:
        assert rt.upper() in q.cypher
    assert "MENTIONED_IN" in q.cypher
    assert "$drugs" in q.cypher


def test_multi_hop_query_returns_cypher_for_drug_plus_species():
    q = multi_hop_query(MatchedEntities(drugs=["amoxicillin"], species=["cat"]))
    assert q is not None
    assert "target.code    IN $species" in q.cypher


def test_multi_hop_query_orders_by_path_hits():
    q = multi_hop_query(MatchedEntities(drugs=["x"], conditions=["y"]))
    assert q is not None
    assert "ORDER BY path_hits DESC" in q.cypher


def test_multi_hop_query_params_have_null_safe_defaults():
    """If only Drug+Condition (no Species), species list must be safe to compare."""
    q = multi_hop_query(MatchedEntities(drugs=["amoxicillin"], conditions=["UTI"]))
    assert q is not None
    # We pass [""] not [] because Neo4j IN [] always returns false but we
    # want the OR-branch to short-circuit on length not on IN.
    assert q.params["species"] == [""]


# ── select_query dispatcher ──────────────────────────────────────────────────


def test_select_query_returns_none_for_empty_entities():
    assert select_query(MatchedEntities(), intent="multi_hop") is None


def test_select_query_routes_multi_hop_to_2hop_when_eligible():
    q = select_query(
        MatchedEntities(drugs=["amox"], conditions=["UTI"]),
        intent="multi_hop",
    )
    assert q is not None
    # 2-hop uses path_hits, 1-hop uses anchor_hits
    assert "path_hits" in q.cypher


def test_select_query_falls_back_to_1hop_when_multi_hop_preconditions_unmet():
    """multi_hop intent + only Drug → falls back to 1-hop (no Condition/Species)."""
    q = select_query(
        MatchedEntities(drugs=["amox"]),
        intent="multi_hop",
    )
    assert q is not None
    assert "anchor_hits" in q.cypher
    assert "path_hits" not in q.cypher


def test_select_query_uses_1hop_for_factual_intent():
    q = select_query(
        MatchedEntities(drugs=["amox"], conditions=["UTI"]),
        intent="factual",
    )
    assert q is not None
    assert "anchor_hits" in q.cypher


def test_select_query_uses_1hop_for_list_intent():
    q = select_query(
        MatchedEntities(drugs=["amox"], conditions=["UTI"]),
        intent="list",
    )
    assert q is not None
    assert "anchor_hits" in q.cypher
