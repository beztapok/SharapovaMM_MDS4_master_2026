"""Chroma retriever with MMR + hierarchy-aware re-rank — spec.md FR-1.

Three responsibilities:

1. **Filter assembly** — combines hard filter `validation_status=approved`
   (Invariant №3 — refusal precondition) with optional `species_csv contains
   <X>` when the query carries a known species hint.

2. **MMR retrieval** — Chroma does not have native MMR yet, so we pull
   `fetch_k=25` candidates and re-rank with `lambda=0.5` to balance
   relevance vs diversity. Critical for structured chunks
   (geographic_distribution per-area, matrix per-cell) which are nearly
   identical semantically — without MMR top-K returns 10 near-duplicates.

3. **Hierarchy-aware re-rank** — when a retrieved chunk has
   `content_type=structured_*_<role>` and role indicates child, we look
   up its parent in Postgres (`chunk_metadata.parent_chunk_id`) and pull
   the master via `collection.get(ids=...)`. The master carries the
   narrative + scope that gives the atomic child fact its context.

Returns `list[RetrievedChunk]` ready to be passed into the prompt
template.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import numpy as np
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc_agent.config import get_settings
from vetdoc_agent.core.encoder import embed_query

logger = logging.getLogger(__name__)

# Content-types whose role is "child" (an atomic fact inside a structured
# master). When such a chunk lands in top-K, its master is pulled for
# context. List is derived from infrastructure/chunking/structured_chunker.py
# in Phase 1.
CHILD_CONTENT_TYPES = frozenset({
    "structured_decision_tree_outcome",
    "structured_procedure_step",
    "structured_matrix_cell",
    "structured_dosing_modifier",
    "structured_differential_diagnosis",
    "structured_correlation_effect",
    "structured_life_cycle_stage",
    "structured_life_cycle_transition",
    "structured_life_cycle_zoonotic",
    "structured_geographic_distribution_area",
    "structured_geographic_distribution_variant",
})


@dataclass
class RetrievedChunk:
    """One chunk plus its full metadata + retrieval audit info."""

    chunk_id: str
    document: str
    metadata: dict
    distance: float | None = None
    pulled_as_master: bool = False
    # Original child chunk_id when this row is a master pulled via hierarchy
    # re-rank — useful for audit ("master pulled because of child X").
    triggered_by_child: str | None = None

    def to_log(self) -> dict[str, Any]:
        """Compact representation for agent_queries.retrieved JSONB column."""
        m = self.metadata or {}
        return {
            "chunk_id": self.chunk_id,
            "distance": self.distance,
            "content_type": m.get("content_type"),
            "page_start": m.get("page_start"),
            "page_end": m.get("page_end"),
            "heading_path": m.get("heading_path"),
            "document_title": m.get("document_title"),
            "pulled_as_master": self.pulled_as_master,
            "triggered_by_child": self.triggered_by_child,
        }


@lru_cache(maxsize=1)
def get_chroma_collection():
    """Reuse the Phase 1 Chroma helper to keep one connection pool."""
    from vetdoc.infrastructure.chromadb_client import get_collection

    settings = get_settings()
    return get_collection(name=settings.chroma_collection)


def build_where_filter(
    *, species: str | None = None, include_deprecated: bool = False,
) -> dict:
    """Assemble Chroma `where` clause for the metadata-side filter.

    Always includes `validation_status=approved` (hard requirement from
    Invariant №3 — Refusal Mechanism precondition).

    Phase 4 Sprint 3 — also excludes ``is_deprecated=True`` by default so
    that conflict-resolution archives drop out of retrieval. The
    ``include_deprecated`` kwarg is the opt-in escape hatch for future
    Phase 4.5 historical query intents ("how did we treat X 10 years
    ago?"); production agent paths leave it False.

    Note on species: Chroma `where` does NOT support `$contains` on string
    fields (only `$eq` / `$in` / numeric ops). Phase 1 stores species as a
    CSV string ("cat,dog,sheep") to keep payload flat, so substring-style
    matching has to happen Python-side AFTER Chroma returns candidates.
    See `species_matches_csv` + the caller in `retrieve`. The `species`
    kwarg here is accepted for API symmetry but does NOT alter the where
    clause — kept for forward-compat if we move to a multi-valued field.

    Note on is_deprecated: a boolean field (NOT timestamp comparison)
    avoids Chroma's unreliable ``$eq: None`` semantics — see Phase 3 §11
    discovery on the same gotcha pattern. Chunks pushed before Phase 4
    don't have the field at all, which Chroma treats as falsy under
    ``$ne: True`` — correctly NOT filtering them out (legacy behavior).
    """
    if include_deprecated:
        return {"validation_status": {"$eq": "approved"}}
    # Chroma requires top-level conjunction of multiple filters to use the
    # explicit ``$and`` operator — a flat multi-key dict is rejected
    # ("Expected where to have exactly one operator"). One operator at
    # the root, list of leaf clauses underneath.
    return {
        "$and": [
            {"validation_status": {"$eq": "approved"}},
            {"is_deprecated": {"$ne": True}},
        ]
    }


def species_matches_csv(csv: str | None, species: str) -> bool:
    """True iff `species` (an exact taxonomy atom like 'dog') is in `csv`
    (`"cat,dog,sheep"`), OR `csv` is empty / null.

    Sprint 7 Fix B addendum (2026-05-18): empty species treated as
    UNIVERSAL ADVICE. The `auto_tag_species.py` tagger explicitly leaves
    `species=[]` on generic recommendations (e.g. "Feeding commercial
    diets or cooked food (65°C / 10 min)" on c8333f56 p.8 is a parasite
    prevention rule that applies to ALL species). Previous behaviour
    (return False on empty) dropped these chunks from any species-filtered
    query — the very §11.8 issue: «65°C» wasn't reaching the cat-prevention
    response because cooked-food advice carries no species tag. We now
    include empty-species chunks alongside species-matching ones.

    Risk: chunks where the tagger missed a species would also slip
    through. Acceptable trade-off — the tagger's false-negatives are
    drowned by relevance scoring; the false-positive of "I asked about
    cats and got a generic-prevention bullet" is the desired behaviour
    for list-style queries.
    """
    if not species:
        return False
    if not csv:
        # Empty species CSV = universal advice (auto_tag tagger leaves
        # it empty when the chunk isn't species-specific). Include in
        # any species-filtered query.
        return True
    return species in [s.strip() for s in csv.split(",") if s.strip()]


def mmr_rerank(
    candidates: list[RetrievedChunk],
    embeddings: list[list[float]],
    query_embedding: list[float],
    *,
    k: int,
    lambda_mult: float,
) -> list[RetrievedChunk]:
    """Maximal Marginal Relevance re-rank.

    `candidates[i]` and `embeddings[i]` are aligned by index. Returns at
    most `k` chunks selected for relevance + diversity:

        score(c) = lambda * relevance(c, q) - (1 - lambda) * max(sim(c, s) for s in selected)

    With lambda=0.5 we balance evenly. lambda=1.0 collapses to pure top-K
    relevance; lambda=0.0 maximizes diversity ignoring relevance.
    """
    if not candidates:
        return []
    q_vec = np.array(query_embedding)
    cand_vecs = [np.array(e) for e in embeddings]

    selected: list[int] = []
    remaining = list(range(len(candidates)))

    # First pick — pure relevance (smallest distance = most similar).
    first = min(remaining, key=lambda i: candidates[i].distance or 1.0)
    selected.append(first)
    remaining.remove(first)

    while remaining and len(selected) < k:
        best_i = remaining[0]
        best_score = -float("inf")
        for i in remaining:
            relevance = 1.0 - (candidates[i].distance or 0.0)
            sim_to_selected = max(
                _cosine_sim(cand_vecs[i], cand_vecs[s]) for s in selected
            )
            score = lambda_mult * relevance - (1.0 - lambda_mult) * sim_to_selected
            if score > best_score:
                best_score = score
                best_i = i
        selected.append(best_i)
        remaining.remove(best_i)

    return [candidates[i] for i in selected]


def _cosine_sim(a: np.ndarray, b: np.ndarray) -> float:
    denom = (np.linalg.norm(a) * np.linalg.norm(b)) + 1e-9
    return float(np.dot(a, b) / denom)


async def coalesce_selected_pages(
    session: AsyncSession,
    chunks: list[RetrievedChunk],
    *,
    min_hits: int,
) -> list[RetrievedChunk]:
    """Sprint 7 Fix C v3 — page coalescing for list-style queries.

    For each (document_id, page_start) in the selection that has
    `≥ min_hits` chunks, fetch ALL approved chunks from that page via
    Postgres and Chroma `get(ids=...)`. This guarantees generic-prevention
    bullets (low embedding similarity vs. specific cat-prevention query
    but living on the same physical page as the introduction the model
    DID retrieve) reach the prompt.

    Used only for list-intent queries; factual queries pass `min_hits=0`
    to skip this entirely (default behaviour).
    """
    if not chunks or min_hits <= 0:
        return chunks

    # Count hits per (document_id, page_start)
    page_hits: dict[tuple[str, int], int] = {}
    for c in chunks:
        m = c.metadata or {}
        doc_id = m.get("document_id")
        page = m.get("page_start")
        if not doc_id or page is None:
            continue
        page_hits[(str(doc_id), int(page))] = page_hits.get((str(doc_id), int(page)), 0) + 1
    key_pages = [(d, p) for (d, p), n in page_hits.items() if n >= min_hits]
    if not key_pages:
        return chunks

    # Postgres: every approved chunk_id on each key page.
    # Build the WHERE clause as a tuple-list — psycopg expands cleanly.
    # Keep page_start as int (asyncpg refuses str → integer).
    placeholders = []
    params: dict[str, str | int] = {}
    for i, (doc_id, page) in enumerate(key_pages):
        placeholders.append(f"(CAST(:d{i} AS uuid), :p{i})")
        params[f"d{i}"] = doc_id
        params[f"p{i}"] = int(page)
    sql = (
        "SELECT id::text FROM chunks "
        "WHERE (document_id, page_start) IN (" + ",".join(placeholders) + ") "
        "AND validation_status = 'approved'"
    )
    rows = (await session.execute(sql_text(sql), params)).all()
    full_ids = [r[0] for r in rows]
    if not full_ids:
        return chunks

    already = {c.chunk_id for c in chunks}
    missing = [i for i in full_ids if i not in already]
    if not missing:
        return chunks

    collection = get_chroma_collection()
    raw = collection.get(ids=missing, include=["documents", "metadatas"])
    fetched: list[RetrievedChunk] = []
    for doc, meta, id_ in zip(
        raw.get("documents") or [],
        raw.get("metadatas") or [],
        raw.get("ids") or [],
    ):
        fetched.append(RetrievedChunk(
            chunk_id=id_,
            document=doc,
            metadata=meta or {},
            distance=None,            # not from a similarity search
            pulled_as_master=False,
        ))
    logger.info(
        "page-coalesce: %d key pages → +%d chunks (was %d, now %d)",
        len(key_pages), len(fetched), len(chunks), len(chunks) + len(fetched),
    )
    return chunks + fetched


async def pull_masters_for_children(
    session: AsyncSession,
    chunks: list[RetrievedChunk],
) -> list[RetrievedChunk]:
    """For each child chunk in `chunks`, look up its parent in Postgres
    and append the master (deduped by id).

    Single round-trip to Postgres for all parent_chunk_ids, then a single
    Chroma `get(ids=...)` for all masters. Output is `chunks + new_masters`
    (preserving order; masters appended at the end).
    """
    child_ids = [
        c.chunk_id for c in chunks
        if (c.metadata or {}).get("content_type") in CHILD_CONTENT_TYPES
    ]
    if not child_ids:
        return chunks

    # One SQL query: child_id → parent_chunk_id (NULL skipped)
    rows = (await session.execute(
        sql_text(
            "SELECT chunk_id::text, parent_chunk_id::text "
            "FROM chunk_metadata "
            "WHERE chunk_id = ANY(CAST(:ids AS uuid[])) "
            "  AND parent_chunk_id IS NOT NULL"
        ),
        {"ids": child_ids},
    )).all()

    if not rows:
        return chunks

    already_present = {c.chunk_id for c in chunks}
    # parent_id → [child_id, ...] for audit
    parent_to_children: dict[str, list[str]] = {}
    for child_id, parent_id in rows:
        parent_to_children.setdefault(parent_id, []).append(child_id)

    # Skip parents already in top-K (MMR may have picked the master too).
    parents_to_fetch = [p for p in parent_to_children if p not in already_present]
    if not parents_to_fetch:
        return chunks

    collection = get_chroma_collection()
    masters_raw = collection.get(
        ids=parents_to_fetch,
        include=["documents", "metadatas"],
    )

    new_masters: list[RetrievedChunk] = []
    for doc, meta, id_ in zip(
        masters_raw.get("documents") or [],
        masters_raw.get("metadatas") or [],
        masters_raw.get("ids") or [],
    ):
        triggered_by = parent_to_children.get(id_, [None])[0]
        new_masters.append(RetrievedChunk(
            chunk_id=id_,
            document=doc,
            metadata=meta or {},
            distance=None,
            pulled_as_master=True,
            triggered_by_child=triggered_by,
        ))

    return chunks + new_masters


async def retrieve(
    query: str,
    *,
    session: AsyncSession,
    species: str | None = None,
    k: int | None = None,
    fetch_k: int | None = None,
    lambda_mult: float | None = None,
    two_pass_top_k: int = 0,
    coalesce_pages_min_hits: int = 0,
) -> list[RetrievedChunk]:
    """Top-level retrieval pipeline: embed → Chroma → MMR → hierarchy.

    Per-call overrides (k/fetch_k/lambda) for tests; defaults come from
    AgentSettings so config drift stays controllable.

    Sprint 7 Fix C: when `two_pass_top_k > 0`, additionally union the top
    N candidates by pure embedding distance (no MMR diversity penalty)
    onto the MMR-selected set. This rescues HIGH-RELEVANCE chunks that
    MMR demoted because they're semantically similar to already-selected
    ones — exactly the failure mode of list-style queries where page 8
    cooked-food bullets ranked low on a UA cat-prevention query, MMR then
    diversified them out entirely.
    """
    settings = get_settings()
    k = k or settings.agent_retrieval_k
    fetch_k = fetch_k or settings.agent_retrieval_fetch_k
    lambda_mult = lambda_mult if lambda_mult is not None else settings.agent_retrieval_mmr_lambda

    q_emb = embed_query(query)
    collection = get_chroma_collection()
    where = build_where_filter(species=species)

    # When species filter is active, pull a wider net because the
    # Python-side post-filter (Chroma `$contains` unsupported) may drop
    # significant fraction of candidates. 3× headroom heuristic.
    effective_fetch_k = fetch_k * 3 if species else fetch_k

    raw = collection.query(
        query_embeddings=[q_emb],
        n_results=effective_fetch_k,
        where=where,
        include=["documents", "metadatas", "distances", "embeddings"],
    )

    # Chroma returns embeddings as numpy arrays whose truthiness raises
    # `ValueError: ambiguous truth value`. Don't `or []` on these — pull
    # the first row explicitly and rely on `zip` short-circuiting on shorter
    # iterables when one is empty.
    docs = raw.get("documents") or [[]]
    metas = raw.get("metadatas") or [[]]
    dists = raw.get("distances") or [[]]
    embs = raw.get("embeddings")
    ids = raw.get("ids") or [[]]
    docs0 = docs[0] if docs else []
    metas0 = metas[0] if metas else []
    dists0 = dists[0] if dists else []
    embs0 = embs[0] if embs is not None and len(embs) > 0 else []
    ids0 = ids[0] if ids else []

    candidates: list[RetrievedChunk] = []
    embeddings_aligned: list[list[float]] = []
    for doc, meta, dist, emb, id_ in zip(docs0, metas0, dists0, embs0, ids0):
        # Python-side species post-filter (see build_where_filter docstring).
        # Empty species_csv → chunk excluded when species hint is active,
        # which is the same effect Phase 1 untagged chunks had under the
        # native `where` clause we tried first.
        if species:
            csv = (meta or {}).get("species_csv", "")
            if not species_matches_csv(csv, species):
                continue
        candidates.append(RetrievedChunk(
            chunk_id=id_,
            document=doc,
            metadata=meta or {},
            distance=float(dist),
        ))
        embeddings_aligned.append(list(emb))

    if not candidates:
        logger.info("retrieve: 0 chunks for query=%r species=%r", query[:80], species)
        return []

    selected = mmr_rerank(
        candidates, embeddings_aligned, q_emb,
        k=k, lambda_mult=lambda_mult,
    )

    # Fix C two-pass: union the top-N candidates by pure embedding
    # distance, dedupe by chunk_id. Keeps the MMR diversity benefit
    # while restoring high-relevance chunks that MMR dropped.
    if two_pass_top_k > 0:
        selected_ids = {c.chunk_id for c in selected}
        by_distance = sorted(candidates, key=lambda c: c.distance or 0.0)
        for c in by_distance[:two_pass_top_k]:
            if c.chunk_id not in selected_ids:
                selected.append(c)
                selected_ids.add(c.chunk_id)

    # Fix C v3 — page coalescing: for any (document, page) that already
    # has ≥ coalesce_pages_min_hits chunks in `selected`, pull ALL approved
    # chunks from that page via Postgres. This rescues generic-prevention
    # bullets whose e5 similarity to the user query is low (e.g. c8333f56
    # p.8 chunk "65°C cooked food" had post-filter rank 80/177 — invisible
    # to MMR/two-pass but trivially included once we ask "fetch all of
    # page 8"). Only triggered for list-intent callers (others pass 0).
    if coalesce_pages_min_hits > 0 and selected:
        selected = await coalesce_selected_pages(
            session, selected, min_hits=coalesce_pages_min_hits,
        )

    augmented = await pull_masters_for_children(session, selected)

    logger.info(
        "retrieve: query=%r species=%r → %d candidates → %d selected → %d after hierarchy",
        query[:80], species, len(candidates), len(selected), len(augmented),
    )
    return augmented


# ── Light heuristic species extractor — Sprint 1 placeholder ────────────────
# Sprint 3 will replace this with the proper `preprocess` node that uses
# vetdoc.domain.taxonomy normalization across UA/RU/EN/DE labels.
#
# Each entry is (token, kind) where kind ∈ {"word", "stem"}:
#   "word" — strict full-word match (cat, dog, feline). Prevents `cat`
#            matching inside `category`.
#   "stem" — match at word start, allow Cyrillic continuation. Lets `щен`
#            match `щенок`/`щенку`/`щенкам` without listing every form.
_SPECIES_VOCAB_HINTS: dict[str, list[tuple[str, str]]] = {
    "cat": [
        ("cat", "word"), ("feline", "word"),
        ("кошк", "stem"), ("кот", "stem"), ("кіт", "word"), ("кота", "word"),
    ],
    "dog": [
        ("dog", "word"), ("canine", "word"), ("puppy", "word"), ("puppies", "word"),
        ("собак", "stem"), ("пёс", "word"), ("пес", "word"),
        ("щен", "stem"), ("цуцен", "stem"),
    ],
    "rabbit": [
        ("rabbit", "word"), ("rabbits", "word"),
        ("крол", "stem"),
    ],
    "horse": [
        ("horse", "word"), ("equine", "word"),
        ("конь", "word"), ("кін", "stem"), ("конь", "word"), ("лошад", "stem"),
    ],
}


# ── Foreign-species leak detector (legal-safety backstop) ───────────────────
# When the user asks about a SPECIFIC species and the answer nonetheless
# names OTHER species (typically because a mis-tagged "universal" dose chunk
# leaked in — e.g. an amoxicillin table with cat/dog/rabbit rows but empty
# species_csv), showing those other species' doses is a liability risk: the
# operator might apply the wrong dose. This detector lets the API force a
# clean no_species refusal in that case.
#
# Patterns are deliberately STRICTER than `_SPECIES_VOCAB_HINTS` — they scan
# long answer text, not short queries, so we drop ambiguous stems (e.g. bare
# "кот" would match UA «котрий»=which; "кін" would match «кінець»=end) in
# favour of explicit word forms. Bias is toward NOT false-positiving on
# ordinary prose while still catching labelled dose rows like «Собака:».
_FOREIGN_SPECIES_PATTERNS: dict[str, list[str]] = {
    "cat": [r"\bcat\b", r"\bcats\b", r"\bfeline\b",
            r"\bкішк\w*", r"\bкошк\w*", r"\bкіт\b", r"\bкота\b",
            r"\bкоту\b", r"\bкоти\b", r"\bкотів\b", r"\bкотам\b", r"\bкотах\b"],
    "dog": [r"\bdog\b", r"\bdogs\b", r"\bcanine\b", r"\bpupp\w*",
            r"\bсобак\w*", r"\bсобац\w*", r"\bпес\b", r"\bпса\b", r"\bпсу\b",
            r"\bпси\b", r"\bщен\w*", r"\bцуцен\w*"],
    "rabbit": [r"\brabbit\w*", r"\bкрол\w*"],
    "horse": [r"\bhorse\w*", r"\bequine\b",
              r"\bкінь\b", r"\bконя\b", r"\bконей\b", r"\bконям\b", r"\bлошад\w*"],
}


def foreign_species_in_text(text: str, asked_species: str | None) -> set[str]:
    """Return the set of known species named in `text` OTHER than
    `asked_species`. Empty set when nothing foreign is found (or when no
    species was asked). Used as a deterministic cross-species leak guard.
    """
    if not text or not asked_species:
        return set()
    # Strip citation brackets first: a citation like
    # `[WSAVA..., Core vaccines for shelter dogs and cats, p.22]` names the
    # source DOCUMENT (which legitimately covers several species) — it is NOT
    # the model presenting another species' dose. Scanning it would
    # false-positive on every multi-species source. We only care about
    # other-species content in the answer BODY.
    t = re.sub(r"\[[^\]]+\]", " ", text).lower()
    found: set[str] = set()
    for species, patterns in _FOREIGN_SPECIES_PATTERNS.items():
        if species == asked_species:
            continue
        if any(re.search(p, t) for p in patterns):
            found.add(species)
    return found


def naive_extract_species(query: str) -> str | None:
    """Detect a single species hint from a raw query. Returns normalized
    taxonomy value or None. Sprint-1 placeholder — Sprint 3 replaces this
    with the proper preprocess node + full taxonomy lookup.

    Two token kinds:
      * word — `\\b<tok>(?!\\w)` strict full-word (prevents `cat` matching
        inside `category`).
      * stem — `\\b<tok>[\\w]*` allows Cyrillic continuation (`щен` matches
        `щенок`/`щенку`/`щенкам` without listing every inflected form).
    """
    q = query.lower()
    for species, entries in _SPECIES_VOCAB_HINTS.items():
        for tok, kind in entries:
            if kind == "word":
                pattern = r"\b" + re.escape(tok) + r"(?!\w)"
            else:  # stem
                pattern = r"\b" + re.escape(tok) + r"[\w]*"
            if re.search(pattern, q):
                return species
    return None
