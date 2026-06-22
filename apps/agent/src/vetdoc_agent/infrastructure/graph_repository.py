"""Phase 3 Sprint 2 — Neo4j graph repository.

Idempotent MERGE-based writes. Compositions:

  * upsert_entity(label, key_prop, key_value, props) — one Cypher
    MERGE; idempotent. Returns the entity's stable identifier (the
    key value).
  * upsert_relationship(from_label, from_key, ..., type, props,
    composite_keys) — MERGE on a composite key so multiple sources of
    the same (from, type, to) tuple stay as distinct edges (Phase 4
    history). Default composite key includes ``source_doc_id`` +
    ``source_chunk_id`` to preserve provenance.
  * upsert_chunk_link(entity_label, entity_key, chunk_id, props) —
    MERGE the canonical entity-MENTIONED_IN-chunk edge.
  * clear_all() — wipe the graph (debug + ``make graph-rebuild``).
  * stats() — node + edge counts (delegates to Neo4jClient.stats).

All methods take an open ``Neo4jClient`` (lifespan-owned). The repository
itself is stateless — it's a Cypher-statement library, not an ORM.

Parameter safety: every value flows through driver-level ``$param``
substitution; **never** interpolated into the Cypher body.
"""

from __future__ import annotations

import logging
from typing import Any

from vetdoc_agent.infrastructure.neo4j_client import Neo4jClient

logger = logging.getLogger(__name__)


# Allowed labels — closed set, no string-concat surprises from caller input.
_NODE_LABELS = {"Drug", "Condition", "Species", "Topic", "Chunk"}
_KEY_PROPS: dict[str, str] = {
    "Drug": "name_en",
    "Condition": "name_en",
    "Species": "code",
    "Topic": "name",
    "Chunk": "chunk_id",
}


class GraphRepository:
    """Stateless wrapper around Neo4jClient with Phase 3 write helpers."""

    def __init__(self, client: Neo4jClient) -> None:
        self._client = client

    # ── Node upserts ────────────────────────────────────────────────────────

    async def upsert_entity(
        self,
        label: str,
        key_value: str,
        props: dict[str, Any] | None = None,
    ) -> str:
        """MERGE a node by its key prop, set extra ``props`` on creation+match.

        Returns ``key_value`` for chaining.
        """
        if label not in _NODE_LABELS:
            raise ValueError(f"Unknown node label: {label!r}")
        key_prop = _KEY_PROPS[label]
        merge_value = (key_value or "").strip()
        if not merge_value:
            raise ValueError(f"Empty key_value for label {label}")

        # SET both on create and on match so re-runs refresh metadata
        # (e.g. drug category populated on a later pass).
        cypher = (
            f"MERGE (n:{label} {{{key_prop}: $key}}) "
            "SET n += $props "
            "RETURN n"
        )
        await self._client.execute(cypher, {"key": merge_value, "props": props or {}})
        return merge_value

    async def upsert_chunk(self, chunk_props: dict[str, Any]) -> str:
        """Special case — Chunk node with full traceability blob.

        Required: chunk_id, document_id, validation_status.
        Optional: published_year, edition, authority_level (FR-8 hooks),
        heading_path_last, page_start, page_end, document_title.
        """
        chunk_id = chunk_props.get("chunk_id")
        if not chunk_id:
            raise ValueError("Chunk upsert requires chunk_id")
        cypher = (
            "MERGE (c:Chunk {chunk_id: $chunk_id}) "
            "SET c += $props "
            "RETURN c"
        )
        await self._client.execute(
            cypher,
            {"chunk_id": str(chunk_id), "props": {k: v for k, v in chunk_props.items() if k != "chunk_id"}},
        )
        return str(chunk_id)

    # ── Edge upserts ────────────────────────────────────────────────────────

    async def upsert_mentioned_in(
        self,
        entity_label: str,
        entity_key: str,
        chunk_id: str,
        props: dict[str, Any] | None = None,
    ) -> None:
        """MERGE ``(:Entity)-[:MENTIONED_IN]->(:Chunk)``.

        Composite key = (entity_key, chunk_id) — one edge per pair.
        """
        if entity_label not in _NODE_LABELS or entity_label == "Chunk":
            raise ValueError(f"Invalid entity label for MENTIONED_IN: {entity_label!r}")
        key_prop = _KEY_PROPS[entity_label]
        cypher = (
            f"MATCH (e:{entity_label} {{{key_prop}: $ekey}}), (c:Chunk {{chunk_id: $cid}}) "
            "MERGE (e)-[r:MENTIONED_IN]->(c) "
            "SET r += $props"
        )
        await self._client.execute(
            cypher,
            {"ekey": entity_key, "cid": str(chunk_id), "props": props or {}},
        )

    async def upsert_relation(
        self,
        *,
        from_label: str,
        from_key: str,
        relation: str,
        to_label: str,
        to_key: str,
        edge_props: dict[str, Any],
        source_doc_id: str,
        source_chunk_id: str,
    ) -> None:
        """MERGE an inter-entity edge with composite uniqueness key.

        Key = (from, type, to, source_doc_id, source_chunk_id). Two
        books saying the same thing produce two edges — Phase 4 history.

        ``relation`` must be a closed-set RELATION_TYPES value (validated
        by caller from chunk_metadata.relations). We uppercase it for
        Cypher relationship-type readability — INDICATED_FOR not
        indicated_for.
        """
        if from_label not in _NODE_LABELS or from_label == "Chunk":
            raise ValueError(f"Invalid from_label: {from_label!r}")
        if to_label not in _NODE_LABELS or to_label == "Chunk":
            raise ValueError(f"Invalid to_label: {to_label!r}")

        rel_type = relation.upper()
        # Defensive: Neo4j relationship types are identifiers; reject anything
        # that's not [A-Z0-9_]+. Callers pass values from RELATION_TYPES which
        # are already safe, but a typo upstream shouldn't poison the graph.
        if not rel_type.replace("_", "").isalnum():
            raise ValueError(f"Unsafe relation type: {relation!r}")

        from_key_prop = _KEY_PROPS[from_label]
        to_key_prop = _KEY_PROPS[to_label]

        # MERGE relationship by composite key encoded in properties — Neo4j
        # MERGE on a path matches existing edges by ALL properties listed in
        # the MERGE pattern. We rely on (source_doc_id, source_chunk_id) being
        # part of the MERGE props for multi-source preservation.
        cypher = (
            f"MATCH (a:{from_label} {{{from_key_prop}: $from_key}}), "
            f"      (b:{to_label}   {{{to_key_prop}:   $to_key}}) "
            f"MERGE (a)-[r:{rel_type} {{source_doc_id: $source_doc_id, "
            f"                          source_chunk_id: $source_chunk_id}}]->(b) "
            "SET r += $props"
        )
        await self._client.execute(
            cypher,
            {
                "from_key": from_key,
                "to_key": to_key,
                "source_doc_id": source_doc_id,
                "source_chunk_id": source_chunk_id,
                "props": edge_props,
            },
        )

    # ── Maintenance ─────────────────────────────────────────────────────────

    async def clear_all(self) -> None:
        """DETACH DELETE every node — supports ``make graph-rebuild``."""
        await self._client.execute("MATCH (n) DETACH DELETE n")
        logger.warning("Neo4j graph wiped (clear_all)")

    async def stats(self) -> dict[str, int]:
        return await self._client.stats()

    async def stats_by_label(self) -> dict[str, int]:
        """Counts per node label — for /graph/stats endpoint (Sprint 6)."""
        out: dict[str, int] = {}
        for label in _NODE_LABELS:
            rows = await self._client.execute(f"MATCH (n:{label}) RETURN count(n) AS n")
            out[label] = int(rows[0]["n"]) if rows else 0
        return out

    async def edges_by_type(self) -> dict[str, int]:
        rows = await self._client.execute(
            "MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS n ORDER BY n DESC"
        )
        return {row["t"]: int(row["n"]) for row in rows}
