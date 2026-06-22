"""Phase 3 Sprint 4 — U-Retrieval ranker.

Merges vector-retrieved chunks (Phase 2 MMR, distance is cosine-like
[0, 2]) with graph-retrieved chunks (Phase 3, distance is the
``1/(1+hits)`` mapping from ``core/graph_retriever``). Returns the top-K
union sorted by a composite score.

Scoring pipeline:
  1. **Normalize** each side's distance into a similarity in [0, 1]:
       sim_vec   = 1 - clamp(distance, 0, 2) / 2
       sim_graph = 1 - distance        # already in (0, 1] for graph
     (Lower distance = better → flip to "higher = better" for the merge.)
  2. **Weight** the two arms — defaults 0.6 vector / 0.4 graph (Sprint 4
     can tune; Sprint 5 RAGAS benchmark may inform the final ratio).
  3. **Both-source boost** — chunks that appear in BOTH retrievals get a
     1.2× multiplier on their combined score. Cross-confirmation from
     two independent retrieval strategies is a strong signal.
  4. **Cap** to top-K (default 10, matching Phase 2 spec.md §FR-1).

We also build a ``retrieval_source_map`` keyed by chunk_id so downstream
nodes can answer "which source(s) found this chunk?" without re-walking
the input lists — used by /chat/logs UI for debug + Sprint 6 demo.

The ranker is **pure** — no I/O, no Neo4j/Chroma calls. Unit tests cover
all edge cases without fixtures.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


# Defaults — see module docstring. Exposed as module constants so a future
# golden-set tuner can sweep them via env vars without code changes.
#
# Sprint 5 Iteration-2 tune: bumped vector_weight 0.6→0.8 and lowered
# graph_weight 0.4→0.2 after the fix-context benchmark showed graph arm
# drags hybrid Faithfulness below vector-alone (graph chunks with weak
# entity matches add noise that the LLM struggles to ground). Both-
# source boost lifted 1.2→1.5 to compensate — cross-confirmed chunks
# still float to the top.
DEFAULT_VECTOR_WEIGHT = 0.8
DEFAULT_GRAPH_WEIGHT = 0.2
DEFAULT_BOTH_SOURCE_BOOST = 1.5
DEFAULT_TOP_K = 10


@dataclass
class HybridRankerReport:
    """Audit blob for retrieval_meta + /chat/logs."""

    n_vector: int
    n_graph: int
    n_intersection: int
    n_returned: int
    weight_vector: float
    weight_graph: float
    both_source_boost: float
    top_chunk_sources: list[dict]  # [{chunk_id, source, score}, ...]

    def as_log(self) -> dict[str, Any]:
        return {
            "n_vector": self.n_vector,
            "n_graph": self.n_graph,
            "n_intersection": self.n_intersection,
            "n_returned": self.n_returned,
            "weights": {
                "vector": self.weight_vector,
                "graph": self.weight_graph,
                "both_source_boost": self.both_source_boost,
            },
            "top_chunk_sources": self.top_chunk_sources[:10],  # cap for log size
        }


def _vec_similarity(distance: float | None) -> float:
    """Map Chroma cosine distance ∈ [0, 2] → similarity ∈ [0, 1].

    None / NaN distance falls back to 0.5 (neutral) so we don't drop the
    chunk but also don't rank it above explicitly-scored peers.
    """
    if distance is None:
        return 0.5
    d = max(0.0, min(2.0, float(distance)))
    return 1.0 - d / 2.0


def _graph_similarity(distance: float | None) -> float:
    """Map graph_retriever distance ∈ (0, 1] → similarity ∈ [0, 1).

    Graph distance = 1 / (1 + anchor_hits); anchor_hits>=1 → distance<=0.5;
    anchor_hits=0 (shouldn't happen) → distance=1.0 → similarity=0.
    """
    if distance is None:
        return 0.5
    d = max(0.0, min(1.0, float(distance)))
    return 1.0 - d


def merge_chunks(
    vector_chunks: list[dict],
    graph_chunks: list[dict],
    *,
    top_k: int = DEFAULT_TOP_K,
    vector_weight: float = DEFAULT_VECTOR_WEIGHT,
    graph_weight: float = DEFAULT_GRAPH_WEIGHT,
    both_source_boost: float = DEFAULT_BOTH_SOURCE_BOOST,
) -> tuple[list[dict], dict, HybridRankerReport]:
    """Union + score-combine + boost + cap.

    Both input lists are the JSON-serialisable shape produced by
    ``retrieve_node._chunk_to_dict`` / ``graph_retrieve_node._chunk_to_dict``:
    each dict has ``chunk_id``, ``document``, ``metadata``, ``distance``.

    Returns ``(merged_chunks, source_map, report)``:
      * merged_chunks — list of the same dict shape, ordered by combined
        score descending, length ≤ top_k. The ``metadata["source"]`` field
        is rewritten to one of "vector" | "graph" | "both" for the merged
        view.
      * source_map — {chunk_id → {"vector": bool, "graph": bool,
        "score_v": float, "score_g": float, "score_combined": float}}.
      * report — counters + the top-K chunk_id × source roster.
    """
    if vector_weight < 0 or graph_weight < 0:
        raise ValueError("weights must be non-negative")
    if vector_weight + graph_weight == 0:
        raise ValueError("at least one of vector_weight / graph_weight must be > 0")

    # Build per-chunk_id pools (last write wins inside one source — chunks
    # already deduped upstream, but defensive).
    vec_pool: dict[str, dict] = {c["chunk_id"]: c for c in vector_chunks}
    graph_pool: dict[str, dict] = {c["chunk_id"]: c for c in graph_chunks}
    all_ids = set(vec_pool) | set(graph_pool)

    # Normalize → weighted combine → both-source boost.
    weight_sum = vector_weight + graph_weight
    scored: list[tuple[float, str, dict, dict]] = []  # (score, chunk_id, chunk_dict, audit)
    source_map: dict[str, dict] = {}

    for cid in all_ids:
        in_vec = cid in vec_pool
        in_graph = cid in graph_pool
        # Pick the richer copy when chunk appears in both — vector path
        # carries hierarchy re-rank info (pulled_as_master / triggered_by_child)
        # we don't want to lose.
        base = vec_pool[cid] if in_vec else graph_pool[cid]
        # ``base`` is a shallow ref into one of the pools — copy before mutating
        # so the input lists stay untouched (callers may inspect them after).
        chunk = dict(base)
        chunk["metadata"] = dict(base.get("metadata") or {})

        score_v = _vec_similarity(vec_pool[cid].get("distance")) if in_vec else 0.0
        score_g = _graph_similarity(graph_pool[cid].get("distance")) if in_graph else 0.0

        # Weighted average over the sources that found this chunk. We do
        # NOT average over ALL weights — that would penalise vector-only
        # chunks when graph adds 0 contribution.
        active_weight = (vector_weight if in_vec else 0.0) + (graph_weight if in_graph else 0.0)
        weighted = (
            score_v * (vector_weight if in_vec else 0.0)
            + score_g * (graph_weight if in_graph else 0.0)
        ) / max(active_weight, 1e-9)

        boost = both_source_boost if (in_vec and in_graph) else 1.0
        score_combined = weighted * boost

        source_tag = "both" if (in_vec and in_graph) else ("vector" if in_vec else "graph")
        chunk["metadata"]["source"] = source_tag
        chunk["metadata"]["hybrid_score"] = round(score_combined, 4)
        chunk["metadata"]["hybrid_score_v"] = round(score_v, 4) if in_vec else None
        chunk["metadata"]["hybrid_score_g"] = round(score_g, 4) if in_graph else None
        chunk["metadata"]["hybrid_both_source_boost"] = round(boost, 2)

        # distance becomes the "lower is better" inverse of score for
        # downstream sorting code that still uses Chroma convention.
        chunk["distance"] = 1.0 - score_combined

        scored.append((score_combined, cid, chunk, {
            "chunk_id": cid,
            "source": source_tag,
            "score": round(score_combined, 4),
        }))
        source_map[cid] = {
            "vector": in_vec,
            "graph": in_graph,
            "score_v": round(score_v, 4) if in_vec else None,
            "score_g": round(score_g, 4) if in_graph else None,
            "score_combined": round(score_combined, 4),
        }

    # Descending by combined score; tiebreak alphabetic chunk_id for stability.
    scored.sort(key=lambda row: (-row[0], row[1]))
    top = scored[: int(top_k)] if top_k > 0 else scored

    merged = [row[2] for row in top]
    intersection_count = sum(
        1 for cid in all_ids if cid in vec_pool and cid in graph_pool
    )
    report = HybridRankerReport(
        n_vector=len(vec_pool),
        n_graph=len(graph_pool),
        n_intersection=intersection_count,
        n_returned=len(merged),
        weight_vector=vector_weight,
        weight_graph=graph_weight,
        both_source_boost=both_source_boost,
        top_chunk_sources=[row[3] for row in top],
    )
    logger.info(
        "hybrid merge: vec=%d graph=%d both=%d → top_k=%d",
        len(vec_pool), len(graph_pool), intersection_count, len(merged),
    )
    return merged, source_map, report
