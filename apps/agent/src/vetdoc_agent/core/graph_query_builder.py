"""Phase 3 Sprint 3 — Cypher query templates for graph retrieval.

Two query shapes:

  * `entity_to_chunks_query` (1-hop, factual / definitional intent):
        Given matched entities (drugs, conditions, species) — return the
        chunk_ids of every Chunk that MENTIONS at least one entity, with
        a hit-count score (more entities matching = stronger evidence).

  * `multi_hop_query` (2-hop, multi_hop intent):
        Given two anchor entity sets (typically a Drug AND a Species or
        Condition), walk typed relations to find Drug ↔ Condition ↔
        Species patterns. Returns chunk_ids of supporting evidence ranked
        by how many anchors the path resolves.

Param-safety contract (NFR-6):
  * Every value flows through ``$param`` placeholders.
  * The Cypher BODY contains only fixed identifiers (label names,
    relationship-type tokens). Identifiers come from CLOSED sets in
    ``taxonomy.py`` / ``graph_repository._NODE_LABELS`` — we DO NOT take
    them from user input.
  * String-concatenated user input → blocked at the public-API layer.

Both builders return a ``(cypher, params)`` tuple. Callers pass straight
to ``Neo4jClient.execute``. Empty entity sets yield ``None`` to short-
circuit the caller (avoids running an "all chunks" query by accident).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from vetdoc.domain.taxonomy import RELATION_TYPES


@dataclass
class GraphQuery:
    cypher: str
    params: dict


@dataclass
class MatchedEntities:
    """Closed-set entity match for the current query.

    ``drugs`` / ``conditions`` — canonical English names (graph keys).
    ``species`` — taxonomy codes (e.g. "cat", "dog").
    """

    drugs: list[str] = field(default_factory=list)
    conditions: list[str] = field(default_factory=list)
    species: list[str] = field(default_factory=list)

    def total(self) -> int:
        return len(self.drugs) + len(self.conditions) + len(self.species)

    def empty(self) -> bool:
        return self.total() == 0


def entity_to_chunks_query(
    entities: MatchedEntities,
    *,
    limit: int = 30,
) -> GraphQuery | None:
    """1-hop: matched entities → MENTIONED_IN → Chunk.

    Score = number of distinct anchor entities that mention the chunk.
    Cheap ranking signal: a chunk that 3 of the matched entities mention
    is more likely to be the answer than one with a single match.
    """
    if entities.empty():
        return None

    # UNION sub-MATCHes per label — each picks a node by its canonical key
    # then collects the chunks it MENTIONS. Then we GROUP BY chunk_id and
    # count distinct anchor IDs.
    cypher = (
        "MATCH (e) "
        "WHERE "
        "  (e:Drug      AND e.name_en IN $drugs) "
        "  OR (e:Condition AND e.name_en IN $conditions) "
        "  OR (e:Species   AND e.code    IN $species) "
        "WITH e "
        "MATCH (e)-[:MENTIONED_IN]->(c:Chunk) "
        "WITH c, count(DISTINCT e) AS anchor_hits "
        "RETURN c.chunk_id AS chunk_id, "
        "       c.document_id AS document_id, "
        "       c.page_start  AS page_start, "
        "       c.page_end    AS page_end, "
        "       c.heading_path_last AS heading_path_last, "
        "       c.document_title    AS document_title, "
        "       c.published_year    AS published_year, "
        "       anchor_hits "
        "ORDER BY anchor_hits DESC "
        "LIMIT $limit"
    )
    params = {
        "drugs": entities.drugs,
        "conditions": entities.conditions,
        "species": entities.species,
        "limit": int(limit),
    }
    return GraphQuery(cypher=cypher, params=params)


# Whitelist of relation types we will walk for 2-hop queries. Comes from
# the closed RELATION_TYPES enum in Phase 1's taxonomy.py. We expose the
# rel type as a fixed identifier in the Cypher body (not a parameter) to
# avoid runtime construction of relationship-type tokens.
_WALKABLE_RELATION_TYPES_UPPER = tuple(r.upper() for r in RELATION_TYPES)


def multi_hop_query(
    entities: MatchedEntities,
    *,
    limit: int = 30,
) -> GraphQuery | None:
    """2-hop: drug ↔ relation ↔ (condition|species) → MENTIONED_IN → Chunk.

    Triggers when the query has Drug + (Condition OR Species). Returns
    chunks where:
      Drug is connected via ANY whitelisted RELATION_TYPES edge to a
      Condition or Species node that the query also mentioned;
      AND that path has chunk-level provenance via MENTIONED_IN.

    If only one entity TYPE is matched (e.g. only Drug), the query falls
    back to 1-hop semantics — callers should pick entity_to_chunks_query
    in that case.
    """
    if entities.empty():
        return None
    has_drug = bool(entities.drugs)
    has_condition_or_species = bool(entities.conditions or entities.species)
    if not (has_drug and has_condition_or_species):
        # Fall back to 1-hop — caller can re-invoke entity_to_chunks_query.
        return None

    # We walk every whitelisted relation in a single MATCH using the
    # `|` Cypher relationship-pattern union. This stays parameter-free in
    # the BODY (rel-type tokens hardcoded from closed enum) while the
    # entity values themselves flow through $params.
    rel_pattern = "|".join(_WALKABLE_RELATION_TYPES_UPPER)
    cypher = (
        f"MATCH (d:Drug)-[r:{rel_pattern}]->(target) "
        "WHERE d.name_en IN $drugs "
        "  AND ("
        "       (target:Condition AND target.name_en IN $conditions) "
        "    OR (target:Species   AND target.code    IN $species) "
        "  ) "
        "WITH d, type(r) AS rel_type, target, r "
        "MATCH (d)-[:MENTIONED_IN]->(c:Chunk) "
        "WITH c, count(DISTINCT r) AS path_hits, "
        "     collect(DISTINCT rel_type) AS rel_types_matched "
        "RETURN c.chunk_id          AS chunk_id, "
        "       c.document_id       AS document_id, "
        "       c.page_start        AS page_start, "
        "       c.page_end          AS page_end, "
        "       c.heading_path_last AS heading_path_last, "
        "       c.document_title    AS document_title, "
        "       c.published_year    AS published_year, "
        "       path_hits, "
        "       rel_types_matched "
        "ORDER BY path_hits DESC "
        "LIMIT $limit"
    )
    params = {
        "drugs": entities.drugs,
        # NULL-safe defaults — Neo4j accepts empty list comparisons.
        "conditions": entities.conditions or [""],
        "species": entities.species or [""],
        "limit": int(limit),
    }
    return GraphQuery(cypher=cypher, params=params)


def select_query(
    entities: MatchedEntities,
    *,
    intent: str,
    limit: int = 30,
) -> GraphQuery | None:
    """Top-level dispatcher.

    multi_hop intent + Drug + (Condition|Species) → multi_hop_query.
    Otherwise → entity_to_chunks_query (1-hop).
    Returns None if no entities matched (caller short-circuits).
    """
    if entities.empty():
        return None
    if intent == "multi_hop":
        q = multi_hop_query(entities, limit=limit)
        if q is not None:
            return q
        # Fall through to 1-hop if multi-hop preconditions not met.
    return entity_to_chunks_query(entities, limit=limit)
