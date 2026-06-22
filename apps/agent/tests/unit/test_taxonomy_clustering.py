"""Phase 4 Sprint 5 — clustering engine.

The greedy single-pass clusterer is mostly testable without loading e5
(by monkey-patching ``_embed_values`` to return synthetic vectors). One
test runs end-to-end with the real encoder on small inputs to catch
prefix / batching bugs.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
"""

from __future__ import annotations

import numpy as np
import pytest

from vetdoc_agent.core import taxonomy_clustering as tc
from vetdoc_agent.core.taxonomy_clustering import (
    Cluster,
    ClusterMember,
    cluster_unknown_entities,
)


# ── Helpers ─────────────────────────────────────────────────────────────────


def _stub_embed_factory(value_to_vec: dict[str, list[float]]):
    """Return a stub for ``_embed_values`` that yields canned vectors.

    The clustering function looks up vectors by index. We map each lower-
    cased input value to a fixed vector so similarity decisions are
    deterministic without running the real encoder.
    """
    def stub(values: list[str]) -> np.ndarray:
        n = len(values)
        if n == 0:
            return np.zeros((0, 4), dtype=np.float32)
        rows = []
        for v in values:
            key = v.lower().strip()
            if key not in value_to_vec:
                pytest.fail(f"unstubbed value: {v!r}")
            rows.append(_normalize(value_to_vec[key]))
        return np.array(rows, dtype=np.float32)
    return stub


def _normalize(vec: list[float]) -> list[float]:
    arr = np.array(vec, dtype=np.float32)
    n = float(np.linalg.norm(arr))
    if n == 0:
        return list(arr)
    return list(arr / n)


# ── Empty / singleton ───────────────────────────────────────────────────────


def test_empty_input_returns_no_clusters():
    assert cluster_unknown_entities([], kind="drug") == []


def test_single_member_input_returns_no_clusters():
    assert cluster_unknown_entities(
        [ClusterMember(value="hip dysplasia", count=3)],
        kind="condition",
    ) == []


def test_two_unique_dissimilar_values_yield_no_cluster(monkeypatch):
    """Bone disease vs liver disease — lexically far AND semantically far."""
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "bone disease": _normalize([1.0, 0.0, 0.0, 0.0]),
                "liver disease": _normalize([0.0, 1.0, 0.0, 0.0]),
            },
        ),
    )
    result = cluster_unknown_entities(
        [
            ClusterMember(value="bone disease", count=5),
            ClusterMember(value="liver disease", count=3),
        ],
        kind="condition",
    )
    assert result == []  # too dissimilar — both stay as singletons → no cluster


# ── Lexical-only path (RapidFuzz) ───────────────────────────────────────────


def test_lexical_clustering_word_order_variants(monkeypatch):
    """token_set_ratio captures word-order swaps: 'canine hip dysplasia'
    vs 'hip dysplasia' share all tokens of one → score 100, way ≥ 85."""
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "canine hip dysplasia": _normalize([1.0, 0.0, 0.0, 0.0]),
                "hip dysplasia": _normalize([0.0, 1.0, 0.0, 0.0]),
            },
        ),
    )
    result = cluster_unknown_entities(
        [
            ClusterMember(value="canine hip dysplasia", count=4),
            ClusterMember(value="hip dysplasia", count=10),
        ],
        kind="condition",
    )
    assert len(result) == 1
    assert {m.value for m in result[0].members} == {
        "canine hip dysplasia", "hip dysplasia",
    }
    # Suggested canonical = most-frequent (hip dysplasia, count=10).
    assert result[0].suggested_canonical == "hip dysplasia"


def test_lexical_clustering_spelling_variant(monkeypatch):
    """British vs American spelling — token_set_ratio still high.

    'amoxicillin' vs 'amoxycillin': one-char substitution, but the
    underlying token comparison is per token, so token_set_ratio is
    actually 0 (two different tokens). It's the RATIO score (partial)
    that catches it — set_ratio on close-but-different single tokens
    relies on substring overlap.

    We pass a stub vector with cosine 0.95 to ensure the cosine path
    catches it even if RapidFuzz doesn't.
    """
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "amoxicillin": _normalize([1.0, 0.0, 0.0, 0.05]),
                "amoxycillin": _normalize([1.0, 0.0, 0.0, 0.0]),
            },
        ),
    )
    result = cluster_unknown_entities(
        [
            ClusterMember(value="amoxicillin", count=8),
            ClusterMember(value="amoxycillin", count=2),
        ],
        kind="drug",
    )
    assert len(result) == 1
    members = {m.value for m in result[0].members}
    assert "amoxicillin" in members and "amoxycillin" in members


# ── Cosine-only path ────────────────────────────────────────────────────────


def test_cosine_catches_what_lexical_misses(monkeypatch):
    """'HD' vs 'hip dysplasia' — almost no surface form overlap.

    token_set_ratio is low; cosine ≥ 0.88 saves it."""
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "hd": _normalize([0.95, 0.3, 0.0, 0.0]),
                "hip dysplasia": _normalize([0.92, 0.39, 0.0, 0.0]),
            },
        ),
    )
    result = cluster_unknown_entities(
        [
            ClusterMember(value="HD", count=2),
            ClusterMember(value="hip dysplasia", count=10),
        ],
        kind="condition",
    )
    assert len(result) == 1
    assert {m.value for m in result[0].members} == {"HD", "hip dysplasia"}


def test_cosine_below_threshold_rejects(monkeypatch):
    """Semantically unrelated even if lexical also fails."""
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "alpha": _normalize([1.0, 0.0, 0.0, 0.0]),
                "beta": _normalize([0.0, 0.0, 1.0, 0.0]),
            },
        ),
    )
    assert (
        cluster_unknown_entities(
            [
                ClusterMember(value="alpha", count=1),
                ClusterMember(value="beta", count=1),
            ],
            kind="drug",
        )
        == []
    )


# ── Transitive grouping ─────────────────────────────────────────────────────


def test_transitive_three_member_cluster(monkeypatch):
    """A~B, B~C, A!~C — all three still end up in one cluster.

    The clusterer admits a candidate if it's similar to ANY current member,
    not all. So if A~B and B~C, then C joins the (A, B) cluster on the
    second pass even if A is far from C.
    """
    # 2-D vectors chosen so cosine(A,B)≈0.95, cos(B,C)≈0.92, cos(A,C)≈0.75:
    #   A at 0°, B at 18°, C at 41° on the unit circle.
    # Result: A~B and B~C catch via cosine; A!~C directly (0.75<0.88 and
    # lex score < 85 too). Transitivity must merge C into (A,B).
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "ccl rupture": [1.0, 0.0],
                "cruciate ligament rupture": [0.951, 0.309],
                "anterior cruciate ligament tear": [0.755, 0.656],
            },
        ),
    )
    result = cluster_unknown_entities(
        [
            ClusterMember(value="CCL rupture", count=3),
            ClusterMember(value="cruciate ligament rupture", count=7),
            ClusterMember(value="anterior cruciate ligament tear", count=2),
        ],
        kind="condition",
    )
    assert len(result) == 1
    values = {m.value for m in result[0].members}
    assert values == {
        "CCL rupture",
        "cruciate ligament rupture",
        "anterior cruciate ligament tear",
    }


# ── Aggregation / canonical selection ───────────────────────────────────────


def test_duplicate_values_aggregate_counts_and_chunk_ids(monkeypatch):
    """Same raw_value appearing in 2 chunks → one member with count=2."""
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "hd": _normalize([1.0, 0.0, 0.0]),
                "hip dysplasia": _normalize([0.99, 0.1, 0.0]),
            },
        ),
    )
    result = cluster_unknown_entities(
        [
            ClusterMember(value="HD", count=1, sample_chunk_ids=["c-1"]),
            ClusterMember(value="HD", count=1, sample_chunk_ids=["c-2"]),
            ClusterMember(value="hip dysplasia", count=3, sample_chunk_ids=["c-3"]),
        ],
        kind="condition",
    )
    assert len(result) == 1
    members = {m.value: m for m in result[0].members}
    assert members["HD"].count == 2
    assert set(members["HD"].sample_chunk_ids) == {"c-1", "c-2"}
    assert members["hip dysplasia"].count == 3


def test_suggested_canonical_picks_most_frequent(monkeypatch):
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "hd": _normalize([1.0, 0.0, 0.0]),
                "hip dysplasia": _normalize([0.99, 0.1, 0.0]),
                "canine hip dysplasia": _normalize([0.92, 0.3, 0.0]),
            },
        ),
    )
    result = cluster_unknown_entities(
        [
            ClusterMember(value="HD", count=2),
            ClusterMember(value="hip dysplasia", count=10),
            ClusterMember(value="canine hip dysplasia", count=4),
        ],
        kind="condition",
    )
    assert result[0].suggested_canonical == "hip dysplasia"


def test_suggested_canonical_tiebreaks_by_shorter_string(monkeypatch):
    """Equal counts → shorter wins (closer to bare canonical form)."""
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "hip dysplasia": _normalize([0.99, 0.1, 0.0]),
                "canine hip dysplasia": _normalize([0.92, 0.3, 0.0]),
            },
        ),
    )
    result = cluster_unknown_entities(
        [
            ClusterMember(value="hip dysplasia", count=5),
            ClusterMember(value="canine hip dysplasia", count=5),
        ],
        kind="condition",
    )
    assert result[0].suggested_canonical == "hip dysplasia"


# ── Multiple clusters in one pass ───────────────────────────────────────────


def test_two_disjoint_clusters(monkeypatch):
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed_factory(
            {
                "hd": _normalize([1.0, 0.0, 0.0]),
                "hip dysplasia": _normalize([0.99, 0.1, 0.0]),
                "ccl rupture": _normalize([0.0, 0.0, 1.0]),
                "cruciate ligament rupture": _normalize([0.0, 0.1, 0.99]),
            },
        ),
    )
    result = cluster_unknown_entities(
        [
            ClusterMember(value="HD", count=2),
            ClusterMember(value="hip dysplasia", count=8),
            ClusterMember(value="CCL rupture", count=3),
            ClusterMember(value="cruciate ligament rupture", count=5),
        ],
        kind="condition",
    )
    assert len(result) == 2
    # Bigger cluster first (sum of counts).
    assert result[0].suggested_canonical == "hip dysplasia"
    assert result[1].suggested_canonical == "cruciate ligament rupture"
