"""Phase 4 Sprint 5 — cluster unknown entity values via two-stage similarity.

Stage 1 — RapidFuzz token_set_ratio ≥ 85 (cheap, lexical, order-insensitive).
Stage 2 — e5-large cosine ≥ 0.88 (semantic confirmation).

The OR-logic between stages catches:
  * pure spelling variants that lexical alone would handle ("Amoxicillin"
    vs "Amoxycillin") — RapidFuzz hits, cosine inflates.
  * paraphrases that lexical misses ("HD" vs "hip dysplasia") — cosine
    saves it.

Out of scope (per spec §FR-10 «Out of MINIMUM»):
  * LLM-judged canonical naming → just pick `most_frequent_member`.
  * Cross-kind clustering (drug ↔ condition) → caller passes one kind.
  * Auto-merge above cosine 0.95 → curator review is the SSDD pillar; no
    "auto-approve" path.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 5 step 5.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
from rapidfuzz import fuzz

logger = logging.getLogger(__name__)


# Defaults from spec §FR-10. Exposed as kwargs so the precision benchmark
# can sweep without touching production code.
DEFAULT_FUZZ_THRESHOLD: int = 85
DEFAULT_COSINE_THRESHOLD: float = 0.88


@dataclass
class ClusterMember:
    """One raw value contributing to a cluster, with provenance."""
    value: str  # original case preserved for display; normalize on write
    count: int = 1
    sample_chunk_ids: list[str] = field(default_factory=list)


@dataclass
class Cluster:
    """A set of raw values judged similar enough to share a canonical."""
    kind: str  # "drug" | "condition"
    members: list[ClusterMember]
    suggested_canonical: str  # most frequent member value
    source_doc_ids: list[str] = field(default_factory=list)


# ── Embedding helpers ───────────────────────────────────────────────────────


def _embed_values(values: list[str]) -> np.ndarray:
    """Encode each value once with the e5 "passage:" prefix.

    Why "passage:" not "query:"? Both passages and queries hit the same
    vector space in e5; "passage:" is conventional for stored content.
    Clustering compares stored values to each other, so the convention
    matches the indexing prefix used by Phase 1.

    Returns a (N, dim) float32 matrix, normalized (L2). Lazy-imports the
    encoder so test files that mock clustering don't pay the 1.2 GB
    weight-load cost.
    """
    if not values:
        return np.zeros((0, 1024), dtype=np.float32)
    from vetdoc.infrastructure.embedding.e5_encoder import get_encoder

    model = get_encoder()
    vecs = model.encode(
        [f"passage: {v}" for v in values],
        batch_size=16,
        normalize_embeddings=True,
        show_progress_bar=False,
        convert_to_numpy=True,
    )
    return vecs.astype(np.float32)


# ── Similarity primitives ───────────────────────────────────────────────────


def _are_similar(
    value_a: str,
    value_b: str,
    vec_a: np.ndarray,
    vec_b: np.ndarray,
    *,
    fuzz_threshold: int,
    cosine_threshold: float,
) -> bool:
    """OR-logic: lexical hit OR semantic hit → similar.

    token_set_ratio handles word-order + duplicate-token noise; e5 cosine
    handles paraphrases that share little surface form. Either alone is
    insufficient (lexical false-positives on similar letters; cosine
    false-positives on superficially-related medical terms).
    """
    lex_score = fuzz.token_set_ratio(value_a, value_b)
    if lex_score >= fuzz_threshold:
        return True
    # vec_a / vec_b are already L2-normalized so dot = cosine.
    cos = float(np.dot(vec_a, vec_b))
    return cos >= cosine_threshold


# ── Cluster builder ─────────────────────────────────────────────────────────


def cluster_unknown_entities(
    values: list[ClusterMember],
    *,
    kind: str,
    fuzz_threshold: int = DEFAULT_FUZZ_THRESHOLD,
    cosine_threshold: float = DEFAULT_COSINE_THRESHOLD,
) -> list[Cluster]:
    """Greedy single-pass clustering — O(N²) but N is small.

    Each cluster only requires "similar to at least one member" to admit a
    new value — this is the union-find behaviour but without the full
    structure (we add one pass and merge transitively via the visited
    marker). For the parasitology corpus N ≈ 30-50 unknown values per
    kind; we don't need a fancier algorithm.

    Singleton clusters (1 member) are filtered out — they're not useful as
    suggestions (no aliasing happens). Returns clusters with ≥ 2 members.
    """
    if not values:
        return []
    if len(values) == 1:
        return []

    # Deduplicate by value (case-insensitive) before clustering — same
    # raw_value mentioned in multiple chunks should be ONE member with
    # accumulated count + sample chunk ids.
    by_value: dict[str, ClusterMember] = {}
    for m in values:
        key = m.value.lower().strip()
        if not key:
            continue
        if key in by_value:
            existing = by_value[key]
            existing.count += m.count
            existing.sample_chunk_ids.extend(m.sample_chunk_ids)
        else:
            by_value[key] = ClusterMember(
                value=m.value.strip(),
                count=m.count,
                sample_chunk_ids=list(m.sample_chunk_ids),
            )

    members = list(by_value.values())
    if len(members) < 2:
        return []

    raw_strings = [m.value for m in members]
    vectors = _embed_values(raw_strings)

    n = len(members)
    assigned: list[int] = [-1] * n  # cluster index per member; -1 = unassigned
    next_cluster_id = 0

    for i in range(n):
        if assigned[i] != -1:
            continue
        # Open a new cluster anchored on i.
        cluster_id = next_cluster_id
        next_cluster_id += 1
        assigned[i] = cluster_id
        # Sweep remaining unassigned members, admit those similar to ANY
        # member of the current cluster (transitive grouping).
        added_any = True
        while added_any:
            added_any = False
            for j in range(n):
                if assigned[j] != -1:
                    continue
                # Check j against every member already in the cluster.
                for k in range(n):
                    if assigned[k] != cluster_id:
                        continue
                    if _are_similar(
                        raw_strings[j], raw_strings[k],
                        vectors[j], vectors[k],
                        fuzz_threshold=fuzz_threshold,
                        cosine_threshold=cosine_threshold,
                    ):
                        assigned[j] = cluster_id
                        added_any = True
                        break

    # Bucket members by cluster id.
    buckets: dict[int, list[ClusterMember]] = {}
    for idx, cid in enumerate(assigned):
        buckets.setdefault(cid, []).append(members[idx])

    clusters: list[Cluster] = []
    for cid, bucket in buckets.items():
        if len(bucket) < 2:
            continue  # singleton — no aliasing useful
        # Most-frequent member is the suggested canonical. Tie-break by
        # lexicographic shortest (shorter = more "canonical" forms tend to
        # be the bare canonical form rather than a variant).
        bucket_sorted = sorted(
            bucket, key=lambda m: (-m.count, len(m.value), m.value),
        )
        suggested = bucket_sorted[0].value
        clusters.append(
            Cluster(
                kind=kind,
                members=bucket_sorted,
                suggested_canonical=suggested,
            ),
        )
    # Stable ordering — bigger clusters first; curator triages high-impact.
    clusters.sort(key=lambda c: -sum(m.count for m in c.members))
    return clusters
