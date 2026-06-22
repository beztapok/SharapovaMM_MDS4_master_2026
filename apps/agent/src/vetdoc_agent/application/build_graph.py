"""Phase 3 Sprint 2 — Build the Neo4j knowledge graph from Postgres.

Reads ``chunk_metadata`` (drugs / conditions / species / relations) for
all ``validation_status='approved'`` chunks, dedupes entities by
case-insensitive ``name_en`` (or species ``code``), MERGE-s them into
Neo4j, then writes edges. Idempotent — re-run produces identical
counts.

Phase 4 lifecycle hooks (spec §FR-8): each edge carries
``source_doc_id``, ``source_doc_title``, ``source_chunk_id``,
``published_year``, ``edition``, ``authority_level``. Multiple sources
of the same (from, type, to) tuple stay as distinct edges — the
composite MERGE key in ``GraphRepository.upsert_relation`` preserves
them on purpose.

Output: ``BuildReport`` summarising counts + a JSON snapshot in
``/app/data/graph_snapshots/{started_at}.json`` for reproducibility /
defence demo.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, text as sql_text

from vetdoc.domain.taxonomy import (
    VALID_SPECIES,
    normalize_condition,
    normalize_drug,
    normalize_species,
)
from vetdoc_agent.core.taxonomy_normalize import (
    normalize_condition_dyn,
    normalize_drug_dyn,
)
from vetdoc_agent.infrastructure.graph_repository import GraphRepository

logger = logging.getLogger(__name__)


SNAPSHOT_DIR = Path("/app/data/graph_snapshots")


@dataclass
class BuildReport:
    chunks_seen: int = 0
    chunks_with_relations: int = 0
    chunks_with_drugs: int = 0
    chunks_with_conditions: int = 0
    chunks_with_species: int = 0
    drugs_unique: int = 0
    conditions_unique: int = 0
    species_unique: int = 0
    topics_unique: int = 0
    mentioned_in_edges: int = 0
    relation_edges: int = 0
    relations_skipped_endpoint_missing: int = 0
    edges_by_type: dict[str, int] = field(default_factory=dict)
    nodes_by_label: dict[str, int] = field(default_factory=dict)
    started_at: str = ""
    finished_at: str = ""
    duration_seconds: float = 0.0
    cleared_before_build: bool = False

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["duration_seconds"] = round(self.duration_seconds, 2)
        return d


_FETCH_APPROVED_METADATA_SQL = """
SELECT
    c.id::text                AS chunk_id,
    c.document_id::text       AS document_id,
    c.page_start,
    c.page_end,
    c.heading_path,
    c.validation_status::text AS validation_status,
    d.title                   AS document_title,
    d.published_year,
    d.edition,
    d.authority_level,
    COALESCE(cm.species,    '[]'::jsonb) AS species,
    COALESCE(cm.topics,     '[]'::jsonb) AS topics,
    COALESCE(cm.drugs,      '[]'::jsonb) AS drugs,
    COALESCE(cm.conditions, '[]'::jsonb) AS conditions,
    COALESCE(cm.relations,  '[]'::jsonb) AS relations
FROM chunks c
JOIN documents      d  ON d.id = c.document_id
JOIN chunk_metadata cm ON cm.chunk_id = c.id
WHERE c.validation_status = 'approved'
ORDER BY c.document_id, c.index
"""


# Sqlite-compatible variant for unit tests (Postgres cast/jsonb syntax stripped).
_FETCH_APPROVED_METADATA_SQL_SQLITE = """
SELECT
    c.id                       AS chunk_id,
    c.document_id              AS document_id,
    c.page_start,
    c.page_end,
    c.heading_path,
    c.validation_status        AS validation_status,
    d.title                    AS document_title,
    d.published_year,
    d.edition,
    d.authority_level,
    COALESCE(cm.species,    '[]') AS species,
    COALESCE(cm.topics,     '[]') AS topics,
    COALESCE(cm.drugs,      '[]') AS drugs,
    COALESCE(cm.conditions, '[]') AS conditions,
    COALESCE(cm.relations,  '[]') AS relations
FROM chunks c
JOIN documents      d  ON d.id = c.document_id
JOIN chunk_metadata cm ON cm.chunk_id = c.id
WHERE c.validation_status = 'approved'
ORDER BY c.document_id, c."index"
"""


def fetch_approved_metadata(engine: Engine) -> list[dict[str, Any]]:
    """Pull all approved chunks + metadata + document lifecycle. Dialect-aware.

    Production runs against Postgres (full SQL with ::jsonb casts). Unit
    tests run against sqlite which has neither cast operator nor jsonb
    type — we substitute a stripped query when the dialect is sqlite.
    """
    sql = (
        _FETCH_APPROVED_METADATA_SQL_SQLITE
        if engine.dialect.name == "sqlite"
        else _FETCH_APPROVED_METADATA_SQL
    )
    with engine.connect() as conn:
        rows = conn.execute(sql_text(sql)).mappings().all()
    return [dict(row) for row in rows]


def _coerce_jsonb(value: Any) -> Any:
    """psycopg sometimes returns jsonb as already-decoded dict/list, sometimes as str."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value


def _heading_path_last(value: Any) -> str | None:
    data = _coerce_jsonb(value)
    if isinstance(data, list) and data:
        return str(data[-1])
    return None


def _entity_endpoint_key(
    entity_type: str,
    value: str,
    *,
    engine: Engine | None = None,
) -> tuple[str, str] | None:
    """Resolve (label, key) for a relation endpoint, or None if invalid.

    ``entity_type`` comes from the LLM-extracted ``from_type`` / ``to_type``;
    valid values are 'drug' | 'condition' | 'species' (closed set from
    auto_tagger). All three endpoint kinds are normalized through their
    respective taxonomy alias maps — defence-in-depth, even if
    auto_tag_relations.parse_extraction already normalized.

    Phase 4 Sprint 5: when ``engine`` is provided, drug/condition lookups
    consult the dynamic overlay (``taxonomy_aliases_dynamic``) before the
    static seed dict. ``engine=None`` keeps backward-compat with unit
    tests that don't have a real DB.
    """
    et = (entity_type or "").lower().strip()
    raw = (value or "").strip()
    if not raw:
        return None
    if et == "drug":
        canonical = (
            normalize_drug_dyn(engine, raw) if engine is not None
            else normalize_drug(raw)
        ) or raw
        return ("Drug", canonical)
    if et == "condition":
        canonical = (
            normalize_condition_dyn(engine, raw) if engine is not None
            else normalize_condition(raw)
        ) or raw
        return ("Condition", canonical)
    if et == "species":
        code = normalize_species(raw) or (raw if raw in VALID_SPECIES else None)
        if not code:
            return None
        return ("Species", code)
    return None


async def build_graph(
    *,
    engine: Engine,
    repo: GraphRepository,
    clear_first: bool = False,
    snapshot_dir: Path | None = None,
    dry_run: bool = False,
) -> BuildReport:
    """Main Sprint 2 entry point.

    Reads Postgres → MERGE Neo4j → snapshot. Returns BuildReport.
    Set ``clear_first=True`` for ``make graph-rebuild`` semantics
    (wipes Neo4j first, then full rebuild — Sprint 2 acceptance).
    """
    report = BuildReport()
    t0 = time.perf_counter()
    report.started_at = datetime.now(tz=timezone.utc).isoformat()

    if clear_first and not dry_run:
        await repo.clear_all()
        report.cleared_before_build = True

    rows = fetch_approved_metadata(engine)

    report.chunks_seen = len(rows)
    seen_drugs: set[str] = set()
    seen_conditions: set[str] = set()
    seen_species: set[str] = set()
    seen_topics: set[str] = set()

    for row in rows:
        chunk_id = row["chunk_id"]
        doc_id = row["document_id"]
        doc_title = row["document_title"] or ""

        # ── Chunk node (proxy for traceability + lifecycle hooks) ──────────
        chunk_props = {
            "chunk_id": chunk_id,
            "document_id": doc_id,
            "validation_status": row["validation_status"],
            "page_start": int(row["page_start"]),
            "page_end": int(row["page_end"]),
            "heading_path_last": _heading_path_last(row["heading_path"]),
            "document_title": doc_title,
        }
        # FR-8 lifecycle hooks — copy into chunk + edge metadata
        if row["published_year"] is not None:
            chunk_props["published_year"] = int(row["published_year"])
        if row["edition"]:
            chunk_props["edition"] = row["edition"]
        if row["authority_level"]:
            chunk_props["authority_level"] = row["authority_level"]
        if not dry_run:
            await repo.upsert_chunk(chunk_props)

        lifecycle_edge_props = {
            "source_doc_id": doc_id,
            "source_doc_title": doc_title,
            "source_chunk_id": chunk_id,
        }
        if row["published_year"] is not None:
            lifecycle_edge_props["published_year"] = int(row["published_year"])
        if row["edition"]:
            lifecycle_edge_props["edition"] = row["edition"]
        if row["authority_level"]:
            lifecycle_edge_props["authority_level"] = row["authority_level"]

        # ── Species nodes (already normalized at Phase 1) ──────────────────
        species_list = _coerce_jsonb(row["species"]) or []
        if species_list:
            report.chunks_with_species += 1
        for code in species_list:
            if code not in VALID_SPECIES:
                continue
            if not dry_run:
                await repo.upsert_entity("Species", code, {})
            seen_species.add(code)
            if not dry_run:
                await repo.upsert_mentioned_in("Species", code, chunk_id, {})
                report.mentioned_in_edges += 1

        # ── Topics ─────────────────────────────────────────────────────────
        topics_list = _coerce_jsonb(row["topics"]) or []
        for topic in topics_list:
            t = str(topic).strip()
            if not t:
                continue
            if not dry_run:
                await repo.upsert_entity("Topic", t, {})
            seen_topics.add(t)
            if not dry_run:
                await repo.upsert_mentioned_in("Topic", t, chunk_id, {})
                report.mentioned_in_edges += 1

        # ── Drugs ──────────────────────────────────────────────────────────
        drugs_list = _coerce_jsonb(row["drugs"]) or []
        if drugs_list:
            report.chunks_with_drugs += 1
        for drug in drugs_list:
            name_en = (drug.get("name_en") or "").strip()
            if not name_en:
                continue
            # Phase 4 Sprint 1 — collapse alias → canonical at graph
            # construction time. Defence-in-depth alongside parse_extraction
            # normalization: if chunk_metadata was written before Sprint 1
            # or by a path that bypassed parse_extraction, the graph still
            # ends up canonical. Sprint 5: consult dynamic overlay first.
            name_en = normalize_drug_dyn(engine, name_en) or name_en
            props = {
                "name_uk": drug.get("name_uk") or None,
                "category": drug.get("category") or None,
            }
            if not dry_run:
                await repo.upsert_entity("Drug", name_en, props)
            seen_drugs.add(name_en.lower())
            if not dry_run:
                await repo.upsert_mentioned_in(
                    "Drug", name_en, chunk_id,
                    {"mentioned_as": drug.get("mentioned_as") or None},
                )
                report.mentioned_in_edges += 1

        # ── Conditions ─────────────────────────────────────────────────────
        conditions_list = _coerce_jsonb(row["conditions"]) or []
        if conditions_list:
            report.chunks_with_conditions += 1
        for cond in conditions_list:
            name_en = (cond.get("name_en") or "").strip()
            if not name_en:
                continue
            # Phase 4 Sprint 1 — same normalize hop as drugs.
            # Sprint 5: overlay > static > passthrough.
            name_en = normalize_condition_dyn(engine, name_en) or name_en
            props = {
                "name_uk": cond.get("name_uk") or None,
                "icd_vet": cond.get("icd_vet") or None,
            }
            if not dry_run:
                await repo.upsert_entity("Condition", name_en, props)
            seen_conditions.add(name_en.lower())
            if not dry_run:
                await repo.upsert_mentioned_in(
                    "Condition", name_en, chunk_id,
                    {"role": cond.get("role") or None},
                )
                report.mentioned_in_edges += 1

        # ── Relations (typed edges) ────────────────────────────────────────
        relations_list = _coerce_jsonb(row["relations"]) or []
        if relations_list:
            report.chunks_with_relations += 1
        for rel in relations_list:
            from_key = _entity_endpoint_key(
                rel.get("from_type"), rel.get("from_value"), engine=engine,
            )
            to_key = _entity_endpoint_key(
                rel.get("to_type"), rel.get("to_value"), engine=engine,
            )
            if not from_key or not to_key:
                report.relations_skipped_endpoint_missing += 1
                continue

            edge_props = dict(lifecycle_edge_props)  # snapshot copy
            if rel.get("context"):
                edge_props["context"] = str(rel["context"])[:200]

            from_label, from_key_value = from_key
            to_label, to_key_value = to_key

            # Auto-ensure endpoint entities exist (LLM may relate to a node
            # not present in this chunk's drugs/conditions arrays).
            if not dry_run:
                await repo.upsert_entity(from_label, from_key_value, {})
                await repo.upsert_entity(to_label, to_key_value, {})
                await repo.upsert_relation(
                    from_label=from_label,
                    from_key=from_key_value,
                    relation=rel["relation"],
                    to_label=to_label,
                    to_key=to_key_value,
                    edge_props=edge_props,
                    source_doc_id=doc_id,
                    source_chunk_id=chunk_id,
                )
            report.relation_edges += 1

    report.drugs_unique = len(seen_drugs)
    report.conditions_unique = len(seen_conditions)
    report.species_unique = len(seen_species)
    report.topics_unique = len(seen_topics)
    report.finished_at = datetime.now(tz=timezone.utc).isoformat()
    report.duration_seconds = time.perf_counter() - t0

    if not dry_run:
        report.nodes_by_label = await repo.stats_by_label()
        report.edges_by_type = await repo.edges_by_type()

    # ── Snapshot file ───────────────────────────────────────────────────────
    snap_dir = snapshot_dir or SNAPSHOT_DIR
    if not dry_run:
        snap_dir.mkdir(parents=True, exist_ok=True)
        # Filename = started_at (ISO) — Sprint 0 graph_health reads this dir.
        stem = report.started_at.replace(":", "-")  # Windows-safe; harmless on Linux
        snap_path = snap_dir / f"{stem}.json"
        snap_path.write_text(json.dumps(report.as_dict(), indent=2))
        logger.info("Graph snapshot written: %s", snap_path)

    logger.info("BuildReport: %s", report.as_dict())
    return report
