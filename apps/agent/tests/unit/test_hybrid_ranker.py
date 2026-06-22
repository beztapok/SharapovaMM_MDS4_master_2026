"""Phase 3 Sprint 4 — Hybrid ranker unit tests.

All edge cases live here — the ranker is pure, so coverage is cheap
and there's no infra to mock.
"""

from __future__ import annotations

import pytest

from vetdoc_agent.core.hybrid_ranker import (
    DEFAULT_BOTH_SOURCE_BOOST,
    DEFAULT_TOP_K,
    _graph_similarity,
    _vec_similarity,
    merge_chunks,
)


def _vec(chunk_id: str, distance: float = 0.5, doc: str = "vector doc") -> dict:
    return {
        "chunk_id": chunk_id,
        "document": doc,
        "metadata": {"source": "vector"},
        "distance": distance,
        "pulled_as_master": False,
        "triggered_by_child": None,
    }


def _graph(chunk_id: str, distance: float = 0.33, doc: str = "graph doc") -> dict:
    return {
        "chunk_id": chunk_id,
        "document": doc,
        "metadata": {"source": "graph", "graph_anchor_hits": 2},
        "distance": distance,
        "pulled_as_master": False,
        "triggered_by_child": None,
    }


# ── similarity normalization ────────────────────────────────────────────────


def test_vec_similarity_maps_cosine_distance_to_0_1():
    assert _vec_similarity(0.0) == 1.0   # identical → max similarity
    assert _vec_similarity(1.0) == 0.5   # midpoint
    assert _vec_similarity(2.0) == 0.0   # opposite → min
    assert _vec_similarity(None) == 0.5  # missing → neutral


def test_vec_similarity_clamps_outliers():
    assert _vec_similarity(-0.5) == 1.0  # below 0 clamps up
    assert _vec_similarity(3.0) == 0.0   # above 2 clamps down


def test_graph_similarity_inverse_of_distance():
    """distance = 1/(1+hits): hits=1 → 0.5, hits=2 → 0.333, …"""
    assert _graph_similarity(0.5) == 0.5
    assert _graph_similarity(0.333) == pytest.approx(0.667, abs=1e-3)
    assert _graph_similarity(1.0) == 0.0
    assert _graph_similarity(None) == 0.5


# ── merge edge cases ────────────────────────────────────────────────────────


def test_merge_returns_empty_when_both_arms_empty():
    merged, source_map, report = merge_chunks([], [])
    assert merged == []
    assert source_map == {}
    assert report.n_vector == 0
    assert report.n_graph == 0
    assert report.n_returned == 0


def test_merge_vector_only_when_graph_empty():
    merged, source_map, report = merge_chunks([_vec("c1")], [])
    assert len(merged) == 1
    assert merged[0]["chunk_id"] == "c1"
    assert merged[0]["metadata"]["source"] == "vector"
    assert source_map["c1"]["vector"] is True
    assert source_map["c1"]["graph"] is False
    assert report.n_intersection == 0


def test_merge_graph_only_when_vector_empty():
    merged, source_map, report = merge_chunks([], [_graph("c1")])
    assert len(merged) == 1
    assert merged[0]["chunk_id"] == "c1"
    assert merged[0]["metadata"]["source"] == "graph"


def test_merge_both_sources_boosts_chunk():
    """A chunk found by both retrievers gets the DEFAULT_BOTH_SOURCE_BOOST
    score multiplier (Sprint 5 Iter-2 tuned to 1.5×)."""
    # Same chunk_id in both arms — should appear ONCE, scored higher.
    merged, source_map, report = merge_chunks(
        [_vec("c1", distance=0.0)],   # perfect vector match
        [_graph("c1", distance=0.5)],  # 1 anchor hit
    )
    assert len(merged) == 1
    assert merged[0]["metadata"]["source"] == "both"
    assert merged[0]["metadata"]["hybrid_both_source_boost"] == DEFAULT_BOTH_SOURCE_BOOST
    assert source_map["c1"]["vector"] is True
    assert source_map["c1"]["graph"] is True
    assert report.n_intersection == 1


def test_merge_both_source_chunk_ranks_above_single_source():
    """Cross-confirmation boost should put intersection chunks at the top
    even when single-source chunks have equally high raw similarity."""
    merged, _, _ = merge_chunks(
        [_vec("solo_v", distance=0.0), _vec("both", distance=0.0)],
        [_graph("solo_g", distance=0.0), _graph("both", distance=0.0)],
    )
    # "both" should be first (1.2× boost on a perfect score)
    assert merged[0]["chunk_id"] == "both"


def test_merge_preserves_vector_audit_fields_when_in_both_arms():
    """Vector path carries pulled_as_master / triggered_by_child — must
    survive the merge into the unified output."""
    vec = _vec("c1", distance=0.0)
    vec["pulled_as_master"] = True
    vec["triggered_by_child"] = "child-x"
    merged, _, _ = merge_chunks([vec], [_graph("c1", distance=0.5)])
    assert merged[0]["pulled_as_master"] is True
    assert merged[0]["triggered_by_child"] == "child-x"


def test_merge_input_lists_not_mutated():
    """Pure semantics — ranker must not modify caller's lists."""
    vec_in = [_vec("c1", distance=0.0)]
    graph_in = [_graph("c1", distance=0.5)]
    vec_snapshot = vec_in[0]["metadata"].copy()
    graph_snapshot = graph_in[0]["metadata"].copy()

    merge_chunks(vec_in, graph_in)
    assert vec_in[0]["metadata"] == vec_snapshot
    assert graph_in[0]["metadata"] == graph_snapshot


def test_merge_top_k_caps_output():
    """top_k=3 with 5+ chunks per arm → only 3 returned."""
    vec_chunks = [_vec(f"v{i}", distance=0.1 * i) for i in range(5)]
    graph_chunks = [_graph(f"g{i}", distance=0.2) for i in range(5)]
    merged, _, report = merge_chunks(vec_chunks, graph_chunks, top_k=3)
    assert len(merged) == 3
    assert report.n_returned == 3


def test_merge_default_top_k_is_10():
    vec_chunks = [_vec(f"v{i}") for i in range(15)]
    graph_chunks = [_graph(f"g{i}") for i in range(15)]
    merged, _, _ = merge_chunks(vec_chunks, graph_chunks)
    assert len(merged) == DEFAULT_TOP_K == 10


def test_merge_zero_top_k_returns_all():
    vec_chunks = [_vec(f"v{i}") for i in range(5)]
    merged, _, _ = merge_chunks(vec_chunks, [], top_k=0)
    assert len(merged) == 5


def test_merge_orders_by_combined_score_descending():
    """Score-sorted output, lowest distance first (best chunks at top)."""
    merged, _, _ = merge_chunks(
        [_vec("low", distance=2.0), _vec("high", distance=0.0)],
        [],
    )
    assert merged[0]["chunk_id"] == "high"
    assert merged[1]["chunk_id"] == "low"
    assert merged[0]["distance"] <= merged[1]["distance"]


def test_merge_distance_is_lower_is_better_for_downstream_compat():
    """Downstream code (validate, generate) treats lower distance as better.
    After merge, distance = 1 - score_combined (inverse of score)."""
    merged, _, _ = merge_chunks(
        [_vec("c1", distance=0.0)],  # similarity ~ 1.0
        [],
    )
    # Vector-only chunk, perfect distance → score≈1, merged distance≈0
    assert merged[0]["distance"] < 0.1


def test_merge_rejects_negative_weights():
    with pytest.raises(ValueError):
        merge_chunks([_vec("c1")], [_graph("c1")], vector_weight=-0.5)


def test_merge_rejects_all_zero_weights():
    with pytest.raises(ValueError):
        merge_chunks([_vec("c1")], [_graph("c1")], vector_weight=0.0, graph_weight=0.0)


def test_merge_report_top_chunk_sources_truncated_to_10():
    """Sanity — log-friendly report doesn't unbounded-grow."""
    vec_chunks = [_vec(f"v{i}") for i in range(30)]
    _, _, report = merge_chunks(vec_chunks, [], top_k=20)
    log = report.as_log()
    assert len(log["top_chunk_sources"]) <= 10


def test_merge_custom_weights_change_ranking():
    """Heavier graph weight should pull graph-only chunks above vector-only."""
    # Two chunks with equal normalized similarity, equal-weight ranking
    # would tie. Push graph weight up → graph chunk wins.
    merged, _, _ = merge_chunks(
        [_vec("v1", distance=0.0)],   # vector sim = 1.0
        [_graph("g1", distance=0.0)],  # graph sim = 1.0
        vector_weight=0.1, graph_weight=0.9,
    )
    # With heavy graph weight, graph-only chunk should appear first
    assert merged[0]["chunk_id"] == "g1"


def test_merge_score_explainability_in_metadata():
    """Per-chunk metadata carries hybrid_score_v / hybrid_score_g — used
    by /chat/logs UI to explain why a chunk landed where it did."""
    merged, _, _ = merge_chunks(
        [_vec("both_c", distance=0.0)],
        [_graph("both_c", distance=0.5)],
    )
    meta = merged[0]["metadata"]
    assert "hybrid_score" in meta
    assert "hybrid_score_v" in meta
    assert "hybrid_score_g" in meta
    assert meta["hybrid_score_v"] is not None
    assert meta["hybrid_score_g"] is not None


def test_merge_no_overlap_keeps_all_chunks():
    """No chunk_id collisions → union has all 4 chunks."""
    merged, source_map, report = merge_chunks(
        [_vec("v1"), _vec("v2")],
        [_graph("g1"), _graph("g2")],
        top_k=10,
    )
    assert len(merged) == 4
    assert report.n_intersection == 0
    # None of them got the both-source boost
    for c in merged:
        assert c["metadata"]["hybrid_both_source_boost"] == 1.0
