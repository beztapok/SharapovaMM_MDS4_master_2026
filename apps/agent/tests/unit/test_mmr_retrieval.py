"""Sprint 1: MMR re-rank correctness on synthetic embeddings.

Critical test: geographic_distribution chunks share ~95% embedding
similarity (only country names differ). Pure top-K returns 10 copies
of the SAME variant; MMR with λ=0.5 must force diversity by penalizing
chunks similar to already-selected ones.

We use synthetic 4-D embeddings to keep the math obvious — no need to
spin up the real e5 model for this property check.
"""

from __future__ import annotations

import numpy as np

from vetdoc_agent.core.retriever import RetrievedChunk, mmr_rerank


def _chunk(id_: str, distance: float, **meta) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=id_, document=f"text-{id_}",
                          metadata=meta, distance=distance)


def test_mmr_picks_diverse_chunks_over_near_duplicates():
    """Three near-duplicate chunks (same embedding ~) + one orthogonal.
    With lambda=0.5, top-2 must include the orthogonal one — pure top-K
    would pick 2 of the near-duplicates."""
    # Three near-duplicate vectors clustered around [1, 0, 0, 0]
    # plus one orthogonal at [0, 1, 0, 0].
    candidates = [
        _chunk("c1", distance=0.10),    # closest to query
        _chunk("c2", distance=0.11),    # near-dup of c1
        _chunk("c3", distance=0.12),    # near-dup of c1
        _chunk("c4", distance=0.30),    # less relevant but diverse
    ]
    embeddings = [
        [1.0, 0.01, 0.0, 0.0],
        [1.0, 0.0,  0.0, 0.0],     # nearly identical to e[0]
        [0.99, 0.02, 0.0, 0.0],   # nearly identical to e[0]
        [0.0, 1.0,  0.0, 0.0],     # orthogonal
    ]
    query_emb = [1.0, 0.0, 0.0, 0.0]

    selected = mmr_rerank(candidates, embeddings, query_emb, k=2, lambda_mult=0.5)
    ids = [c.chunk_id for c in selected]

    # First pick is always the most relevant (c1).
    assert ids[0] == "c1"
    # Second pick MUST be the orthogonal c4, not a near-duplicate c2/c3.
    assert ids[1] == "c4", (
        f"MMR failed to diversify: picked {ids[1]} instead of c4. "
        f"Pure top-K bug would land here."
    )


def test_lambda_1_collapses_to_top_k_relevance():
    """λ=1.0 ignores diversity entirely → picks 2 most relevant (c1, c2)."""
    candidates = [
        _chunk("c1", distance=0.10),
        _chunk("c2", distance=0.11),
        _chunk("c3", distance=0.12),
        _chunk("c4", distance=0.30),  # less relevant
    ]
    embeddings = [
        [1.0, 0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
    ]
    selected = mmr_rerank(candidates, embeddings, [1.0, 0.0, 0.0, 0.0],
                          k=2, lambda_mult=1.0)
    ids = {c.chunk_id for c in selected}
    assert ids == {"c1", "c2"}


def test_lambda_0_maximizes_diversity_ignoring_relevance():
    """λ=0 picks most-relevant first (no other rule available), then
    most-diverse-from-selected — relevance ignored on subsequent picks."""
    candidates = [
        _chunk("c1", distance=0.10),
        _chunk("c2", distance=0.15),  # near-dup of c1
        _chunk("c3", distance=0.50),  # orthogonal — irrelevant by distance
    ]
    embeddings = [
        [1.0, 0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0, 0.0],   # near-dup
        [0.0, 1.0, 0.0, 0.0],   # orthogonal
    ]
    selected = mmr_rerank(candidates, embeddings, [1.0, 0.0, 0.0, 0.0],
                          k=2, lambda_mult=0.0)
    ids = [c.chunk_id for c in selected]
    assert ids[0] == "c1"
    assert ids[1] == "c3"  # diversity wins over relevance


def test_mmr_returns_all_when_k_exceeds_candidate_count():
    candidates = [_chunk("c1", 0.1), _chunk("c2", 0.2)]
    embeddings = [[1.0, 0.0], [0.0, 1.0]]
    selected = mmr_rerank(candidates, embeddings, [1.0, 0.0], k=10,
                          lambda_mult=0.5)
    assert len(selected) == 2


def test_mmr_handles_empty_input():
    assert mmr_rerank([], [], [1.0, 0.0], k=5, lambda_mult=0.5) == []


def test_mmr_simulates_geographic_distribution_real_pattern():
    """End-to-end realistic case: 5 near-identical per-country chunks
    of E. granulosus Sheep strain + 1 master narrative + 1 variant
    summary. MMR with k=3 should pick the diverse representatives."""
    candidates = [
        _chunk("italy",  distance=0.15, content_type="structured_geographic_distribution_area"),
        _chunk("spain",  distance=0.16, content_type="structured_geographic_distribution_area"),
        _chunk("greece", distance=0.17, content_type="structured_geographic_distribution_area"),
        _chunk("portugal", distance=0.18, content_type="structured_geographic_distribution_area"),
        _chunk("variant_summary", distance=0.25,
               content_type="structured_geographic_distribution_variant"),
        _chunk("master", distance=0.30,
               content_type="structured_geographic_distribution_master"),
    ]
    # Per-area chunks are tightly clustered (mostly same template + country
    # only changing). Variant + master diverge more.
    embeddings = [
        [1.0, 0.01, 0.0, 0.0],   # italy
        [1.0, 0.02, 0.0, 0.0],   # spain  — near-dup
        [1.0, 0.03, 0.0, 0.0],   # greece — near-dup
        [1.0, 0.04, 0.0, 0.0],   # portugal — near-dup
        [0.7, 0.5, 0.0, 0.0],    # variant summary — moderately different
        [0.5, 0.0, 0.5, 0.5],    # master — most different
    ]
    selected = mmr_rerank(candidates, embeddings, [1.0, 0.0, 0.0, 0.0],
                          k=3, lambda_mult=0.5)
    ids = [c.chunk_id for c in selected]

    # First pick is the most relevant area chunk.
    assert ids[0] == "italy"
    # Second and third should be variant + master (not more per-area dupes).
    assert "master" in ids, f"MMR didn't surface the master narrative: {ids}"
    assert "variant_summary" in ids, f"MMR didn't surface the variant summary: {ids}"
