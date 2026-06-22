"""Phase 3 Sprint 3 — Graph retriever.

Entity matching + Cypher execution → list of `RetrievedChunk` ready to
flow into the same generate node as Phase 2's vector retriever.

Pipeline:

  1. **Entity extraction** — pull drugs / conditions / species from the
     query via Phase 2's preprocess hints AND a graph-side fallback
     (substring match against Neo4j node-keys for entities preprocess
     missed). Species go through ``taxonomy.normalize_species`` (Invariant
     №2).
  2. **Cypher dispatch** — ``graph_query_builder.select_query`` picks
     1-hop or 2-hop based on intent + matched entity types.
  3. **Chroma resolve** — Neo4j returns chunk_ids; we fetch the actual
     document text from Chroma via ``collection.get(ids=...)``. We do NOT
     re-query Postgres because Chroma payload already has the metadata
     we need (validation_status / heading_path / page_start) and Chroma
     is the source of truth for chunk TEXT.
  4. **Score → distance mapping** — graph hits have no embedding distance;
     we convert ``anchor_hits`` / ``path_hits`` to a pseudo-distance
     (lower = better) so downstream code can rank uniformly with vector
     output. ``distance = 1 / (1 + hits)`` keeps the scale comparable.

Invariant №3 — chunks in the graph are GUARANTEED to be approved
(Sprint 2 build only ingests chunks with ``validation_status='approved'``),
so we don't need a separate validation check here. The Chroma payload
still surfaces ``validation_status`` for caller inspection.

Source attribution: every returned ``RetrievedChunk`` has
``metadata["source"] = "graph"`` so downstream nodes (generate, validate)
can distinguish graph-origin chunks from vector-origin chunks.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from vetdoc.domain.taxonomy import VALID_SPECIES, normalize_species
from vetdoc_agent.core.graph_query_builder import (
    GraphQuery,
    MatchedEntities,
    select_query,
)
from vetdoc_agent.core.retriever import RetrievedChunk, get_chroma_collection
from vetdoc_agent.infrastructure.neo4j_client import Neo4jClient

logger = logging.getLogger(__name__)


@dataclass
class GraphRetrievalReport:
    """Audit blob — stashed in retrieval_meta for /chat/logs."""

    matched_drugs: list[str]
    matched_conditions: list[str]
    matched_species: list[str]
    cypher: str | None
    rows_returned: int
    chunks_resolved: int
    chunks_dropped_missing_in_chroma: int

    def as_log(self) -> dict[str, Any]:
        return {
            "matched_drugs": self.matched_drugs,
            "matched_conditions": self.matched_conditions,
            "matched_species": self.matched_species,
            "cypher": (self.cypher[:500] + "...") if self.cypher and len(self.cypher) > 500 else self.cypher,
            "rows_returned": self.rows_returned,
            "chunks_resolved": self.chunks_resolved,
            "chunks_dropped_missing_in_chroma": self.chunks_dropped_missing_in_chroma,
        }


# ── Entity matching against the graph ──────────────────────────────────────


async def resolve_entities(
    query: str,
    *,
    neo4j: Neo4jClient,
    species_hint: str | None = None,
    drug_hints: list[str] | None = None,
    condition_hints: list[str] | None = None,
    max_per_label: int = 8,
) -> MatchedEntities:
    """Match Drug / Condition / Species entities mentioned in the query.

    Strategy (cheap → broad):
      * **Closed-set anchors** from preprocess: ``species_hint`` already
        normalized via taxonomy; ``drug_hints`` already canonicalized
        from preprocess._DRUG_NAME_HINTS; ``condition_hints`` likewise
        canonicalized from preprocess._CONDITION_NAME_HINTS (the only way
        Cyrillic disease terms resolve — graph nodes are English-only).
      * **Substring scan over graph node-keys** for whatever preprocess
        missed. Lowercase-fold both sides; uses CONTAINS (case-insensitive
        toLower) so query "amoxicillin" hits Drug(name_en="Amoxicillin").
      * **Species** — normalize_species first; fall back to substring scan
        only over canonical codes (avoids picking up bare letters).

    No LLM call here. Sub-second target. Caller is the graph_retrieve
    LangGraph node which gets the AgentState after preprocess.
    """
    q = (query or "").strip().lower()
    if not q:
        return MatchedEntities()

    # Start with anchors from preprocess.
    drugs: set[str] = set()
    for d in (drug_hints or []):
        d_clean = (d or "").strip()
        if d_clean:
            drugs.add(d_clean)

    species: set[str] = set()
    if species_hint:
        norm = normalize_species(species_hint) or (
            species_hint if species_hint in VALID_SPECIES else None
        )
        if norm:
            species.add(norm)

    conditions: set[str] = set()
    for c in (condition_hints or []):
        c_clean = (c or "").strip()
        if c_clean:
            conditions.add(c_clean)

    # Graph-side substring scan for Drugs + Conditions that preprocess missed.
    # We over-match Cypher-side (filter by substring of q) then cap to
    # max_per_label to avoid blowing prompt budget on a single broad query.
    cypher_drugs = (
        "MATCH (d:Drug) "
        "WHERE toLower(d.name_en) IN $query_tokens "
        "   OR any(t IN $query_tokens WHERE toLower(d.name_en) CONTAINS t) "
        "RETURN d.name_en AS name "
        "LIMIT $cap"
    )
    cypher_conditions = (
        "MATCH (c:Condition) "
        "WHERE any(t IN $query_tokens WHERE toLower(c.name_en) CONTAINS t) "
        "RETURN c.name_en AS name "
        "LIMIT $cap"
    )

    tokens = _meaningful_tokens(q)
    if tokens:
        try:
            drow = await neo4j.execute(cypher_drugs, {"query_tokens": tokens, "cap": max_per_label})
            crow = await neo4j.execute(cypher_conditions, {"query_tokens": tokens, "cap": max_per_label})
        except Exception as exc:  # noqa: BLE001
            logger.warning("resolve_entities: Cypher failed, returning preprocess anchors only: %s", exc)
            drow, crow = [], []
        for r in drow:
            drugs.add(r["name"])
        # Union graph-side English matches onto the preprocess anchors.
        for r in crow:
            conditions.add(r["name"])

    # Species substring fallback — taxonomy-aware. Iterate full alias table
    # so we catch plural / inflected forms ("cats" → cat, "котах" → cat).
    if not species:
        from vetdoc.domain.taxonomy import SPECIES_ALIASES

        for alias, code in SPECIES_ALIASES.items():
            # Word-boundary check against the lowercased query — simple and
            # cheap for the ~50-entry alias table.
            if (
                f" {alias} " in f" {q} "
                or q.startswith(f"{alias} ")
                or q.endswith(f" {alias}")
                or q == alias
            ):
                species.add(code)

    return MatchedEntities(
        drugs=sorted(drugs)[:max_per_label],
        conditions=sorted(conditions)[:max_per_label],
        species=sorted(species)[:max_per_label],
    )


# Stopwords + very-short tokens that are useless for graph node lookup.
# Multilingual but minimal — we just need to drop "for"/"with"/"и"/"з" etc.
_STOPWORDS = frozenset({
    "a", "an", "the", "for", "with", "to", "in", "of", "or", "and",
    "is", "are", "do", "does", "can", "may", "will",
    "у", "і", "в", "з", "за", "на", "по", "при", "як", "що",
    "и", "в", "к", "от", "при", "как", "что",
})


def _meaningful_tokens(query_lower: str) -> list[str]:
    """Split on non-word chars, drop stopwords + tokens shorter than 3."""
    import re as _re
    return [
        t for t in _re.findall(r"[a-zа-яіїєґ]{3,}", query_lower)
        if t not in _STOPWORDS
    ]


# ── Chunk resolution: Neo4j chunk_ids → Chroma documents ───────────────────


def _chroma_get_chunks(chunk_ids: list[str]) -> dict[str, dict]:
    """Look up chunk text + metadata in Chroma by id. Returns id → {document, metadata}.

    Missing ids (chunk deleted between graph build and now) are silently
    skipped — caller increments the "dropped" counter.
    """
    if not chunk_ids:
        return {}
    collection = get_chroma_collection()
    raw = collection.get(ids=chunk_ids, include=["documents", "metadatas"])
    out: dict[str, dict] = {}
    ids = raw.get("ids") or []
    docs = raw.get("documents") or []
    metas = raw.get("metadatas") or []
    for cid, doc, meta in zip(ids, docs, metas):
        out[cid] = {"document": doc or "", "metadata": meta or {}}
    return out


def _score_to_distance(hits: int) -> float:
    """Map a positive integer hit-count to a (0, 1] distance.

    1 hit → 0.5; 2 → 0.333; 3 → 0.25; … 10 → ~0.091. Lower = better,
    matching Chroma's L2 distance convention so the same downstream
    sort code works.
    """
    if hits <= 0:
        return 1.0
    return 1.0 / (1.0 + float(hits))


async def retrieve_graph(
    query: str,
    *,
    neo4j: Neo4jClient,
    intent: str = "factual",
    species_hint: str | None = None,
    drug_hints: list[str] | None = None,
    condition_hints: list[str] | None = None,
    limit: int = 30,
    min_anchor_hits: int = 2,
) -> tuple[list[RetrievedChunk], GraphRetrievalReport]:
    """Main entry point.

    Returns ``(chunks, report)``. Empty list + populated report when no
    entities matched OR when the graph returned no rows — callers should
    surface the report to ``retrieval_meta`` for /chat/logs even on
    refusal paths.

    Sprint 5 Iteration-3 tuning — ``min_anchor_hits`` drops chunks where
    only ONE entity anchored the match. Single-anchor chunks proved
    noisy in the fix-context benchmark (graph_retriever returned chunks
    that mentioned "praziquantel" but had no other context tying them
    to the query). Default 2 — for queries that match only ONE entity
    in the graph, the result will be empty and the hybrid path falls
    back to vector-only.
    """
    entities = await resolve_entities(
        query,
        neo4j=neo4j,
        species_hint=species_hint,
        drug_hints=drug_hints,
        condition_hints=condition_hints,
    )

    if entities.empty():
        return [], GraphRetrievalReport(
            matched_drugs=[], matched_conditions=[], matched_species=[],
            cypher=None, rows_returned=0,
            chunks_resolved=0, chunks_dropped_missing_in_chroma=0,
        )

    query_obj: GraphQuery | None = select_query(entities, intent=intent, limit=limit)
    if query_obj is None:
        return [], GraphRetrievalReport(
            matched_drugs=entities.drugs,
            matched_conditions=entities.conditions,
            matched_species=entities.species,
            cypher=None, rows_returned=0,
            chunks_resolved=0, chunks_dropped_missing_in_chroma=0,
        )

    try:
        rows = await neo4j.execute(query_obj.cypher, query_obj.params)
    except Exception as exc:  # noqa: BLE001
        logger.warning("graph retrieve Cypher failed: %s", exc)
        rows = []

    chunk_ids = [r["chunk_id"] for r in rows if r.get("chunk_id")]
    chroma_blob = _chroma_get_chunks(chunk_ids)

    resolved: list[RetrievedChunk] = []
    dropped = 0
    dropped_weak = 0
    for row in rows:
        cid = row.get("chunk_id")
        if not cid:
            continue
        if cid not in chroma_blob:
            dropped += 1
            continue
        hits = int(row.get("anchor_hits") or row.get("path_hits") or 1)
        # Sprint 5 Iteration-3: drop single-anchor matches when the
        # caller asks for a stricter signal. Falls back gracefully —
        # if EVERY chunk has hits=1 the result is empty and hybrid
        # falls back to vector-only.
        if hits < min_anchor_hits:
            dropped_weak += 1
            continue
        meta = dict(chroma_blob[cid]["metadata"] or {})
        meta["source"] = "graph"
        meta["graph_anchor_hits"] = hits
        if row.get("rel_types_matched"):
            meta["graph_rel_types"] = row["rel_types_matched"]
        resolved.append(
            RetrievedChunk(
                chunk_id=cid,
                document=chroma_blob[cid]["document"],
                metadata=meta,
                distance=_score_to_distance(hits),
                pulled_as_master=False,
                triggered_by_child=None,
            )
        )

    report = GraphRetrievalReport(
        matched_drugs=entities.drugs,
        matched_conditions=entities.conditions,
        matched_species=entities.species,
        cypher=query_obj.cypher,
        rows_returned=len(rows),
        chunks_resolved=len(resolved),
        chunks_dropped_missing_in_chroma=dropped,
    )
    logger.info(
        "graph_retrieve: drugs=%s conditions=%s species=%s rows=%d resolved=%d dropped=%d dropped_weak=%d intent=%s",
        entities.drugs, entities.conditions, entities.species,
        len(rows), len(resolved), dropped, dropped_weak, intent,
    )
    return resolved, report
