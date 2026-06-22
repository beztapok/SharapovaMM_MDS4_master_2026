"""Phase 4 Sprint 5 — mine pending taxonomy suggestions from chunk_metadata.

Scans approved chunks' ``chunk_metadata.drugs`` / ``.conditions`` arrays,
filters out values that already normalize to canonical (overlay + static
dict are honored — those are NOT "unknown"), clusters the remainder via
``core/taxonomy_clustering.cluster_unknown_entities``, and INSERTs new
``taxonomy_suggestions`` rows for any cluster ≥ 2 members.

Idempotency: when a cluster's member set is identical to an existing
pending suggestion (by sorted-tuple of lowercased members), we DON'T
re-insert. The mine job can be re-run safely.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 5 step 6.
"""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, text as sql_text

from vetdoc.domain.taxonomy import normalize_condition, normalize_drug
from vetdoc_agent.core.taxonomy_clustering import (
    Cluster,
    ClusterMember,
    cluster_unknown_entities,
)
from vetdoc_agent.infrastructure.taxonomy_alias_repo import get_overlay_dict

logger = logging.getLogger(__name__)


# How many sample chunk ids per member to surface in the curator UI.
# 3 is enough for a "what does this term mean?" preview without
# bloating the JSONB blob.
SAMPLE_CHUNK_IDS_PER_MEMBER: int = 3


@dataclass
class MineReport:
    """Stats from one mining run — surfaced via API + logged."""
    started_at: str = ""
    finished_at: str = ""
    chunks_scanned: int = 0
    drug_values_total: int = 0
    drug_values_unknown: int = 0
    condition_values_total: int = 0
    condition_values_unknown: int = 0
    clusters_drug: int = 0
    clusters_condition: int = 0
    suggestions_inserted: int = 0
    suggestions_skipped_duplicate: int = 0
    duration_seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)


# ── SQL helpers ─────────────────────────────────────────────────────────────


_FETCH_SQL_PG = """
SELECT
    c.id::text       AS chunk_id,
    c.document_id::text AS document_id,
    COALESCE(cm.drugs,      '[]'::jsonb) AS drugs,
    COALESCE(cm.conditions, '[]'::jsonb) AS conditions
FROM chunks c
JOIN chunk_metadata cm ON cm.chunk_id = c.id
WHERE c.validation_status = 'approved'
"""

_FETCH_SQL_SQLITE = """
SELECT
    c.id          AS chunk_id,
    c.document_id AS document_id,
    COALESCE(cm.drugs,      '[]') AS drugs,
    COALESCE(cm.conditions, '[]') AS conditions
FROM chunks c
JOIN chunk_metadata cm ON cm.chunk_id = c.id
WHERE c.validation_status = 'approved'
"""


def _fetch_metadata_rows(
    engine: Engine, document_ids: list[UUID] | None = None,
) -> list[dict[str, Any]]:
    sql = _FETCH_SQL_SQLITE if engine.dialect.name == "sqlite" else _FETCH_SQL_PG
    if document_ids:
        # Bound a single-doc / cross-doc scope so a re-tag after approve
        # can mine only the affected docs (Sprint 5 step 9).
        clause = (
            " AND c.document_id::text IN :doc_ids"
            if engine.dialect.name != "sqlite"
            else " AND c.document_id IN :doc_ids"
        )
        # Use tuple of strings for IN — SQLAlchemy expand handles it.
        sql += clause.replace(":doc_ids", ":doc_ids")
        with engine.connect() as conn:
            stmt = sql_text(sql).bindparams(
                sql_text(":doc_ids").bindparams(),  # placeholder
            )
            rows = (
                conn.execute(
                    sql_text(sql.replace(":doc_ids", "(:doc_ids_list)")),
                    {"doc_ids_list": tuple(str(d) for d in document_ids)},
                )
                .mappings()
                .all()
            )
        return [dict(r) for r in rows]
    with engine.connect() as conn:
        rows = conn.execute(sql_text(sql)).mappings().all()
    return [dict(r) for r in rows]


def _coerce(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value


# ── Unknown-value extraction ────────────────────────────────────────────────


def _is_unknown_drug(
    raw: str, *, engine: Engine, overlay_drug: dict[str, str],
) -> bool:
    """A drug value is "unknown" if neither overlay nor static dict has it.

    Note: passthrough behaviour of ``normalize_drug`` means it returns the
    lowercased value when no static alias exists. So we check for a real
    canonical mapping, not just "function returned something".
    """
    key = raw.lower().strip()
    if not key:
        return False
    if key in overlay_drug:
        return False
    # Static dict — import at runtime to allow lazy mock in tests.
    from vetdoc.domain.taxonomy import DRUG_ALIASES

    return key not in DRUG_ALIASES


def _is_unknown_condition(
    raw: str, *, engine: Engine, overlay_cond: dict[str, str],
) -> bool:
    key = raw.lower().strip()
    if not key:
        return False
    if key in overlay_cond:
        return False
    from vetdoc.domain.taxonomy import CONDITION_ALIASES

    return key not in CONDITION_ALIASES


# ── Mining job entry point ──────────────────────────────────────────────────


def mine(
    engine: Engine,
    *,
    document_ids: list[UUID] | None = None,
    source_run_id: UUID | None = None,
    fuzz_threshold: int = 85,
    cosine_threshold: float = 0.88,
) -> MineReport:
    """Run one mining pass.

    Args:
      engine: shared SQLAlchemy engine. Same dialect-detect as build_graph.
      document_ids: when supplied, scan only chunks belonging to these docs.
        Used by the post-approve retag-then-remine pipeline.
      source_run_id: optional FK to ``ingestion_runs`` — stamped on each
        inserted suggestion.

    Returns:
      MineReport with counts. Side effect: rows in ``taxonomy_suggestions``.
    """
    report = MineReport()
    t0 = time.perf_counter()
    from datetime import datetime, timezone
    report.started_at = datetime.now(tz=timezone.utc).isoformat()

    # Pull overlay once per kind — every "is unknown" check stays a dict
    # lookup.
    overlay_drug = get_overlay_dict(engine, "drug")
    overlay_cond = get_overlay_dict(engine, "condition")

    rows = _fetch_metadata_rows(engine, document_ids=document_ids)
    report.chunks_scanned = len(rows)

    # Per-kind: { lowercased_value -> ClusterMember (count + sample chunks) }
    drug_members: dict[str, ClusterMember] = {}
    cond_members: dict[str, ClusterMember] = {}
    # Track contributing doc ids per cluster — populated after clustering.
    value_to_doc_ids: dict[str, set[str]] = defaultdict(set)

    for row in rows:
        chunk_id = row["chunk_id"]
        doc_id = row["document_id"]
        for drug in (_coerce(row["drugs"]) or []):
            name = (drug.get("name_en") or "").strip()
            if not name:
                continue
            report.drug_values_total += 1
            if not _is_unknown_drug(
                name, engine=engine, overlay_drug=overlay_drug,
            ):
                continue
            report.drug_values_unknown += 1
            key = name.lower()
            value_to_doc_ids[f"drug::{key}"].add(doc_id)
            m = drug_members.setdefault(
                key, ClusterMember(value=name, count=0, sample_chunk_ids=[]),
            )
            m.count += 1
            if len(m.sample_chunk_ids) < SAMPLE_CHUNK_IDS_PER_MEMBER:
                m.sample_chunk_ids.append(chunk_id)

        for cond in (_coerce(row["conditions"]) or []):
            name = (cond.get("name_en") or "").strip()
            if not name:
                continue
            report.condition_values_total += 1
            if not _is_unknown_condition(
                name, engine=engine, overlay_cond=overlay_cond,
            ):
                continue
            report.condition_values_unknown += 1
            key = name.lower()
            value_to_doc_ids[f"condition::{key}"].add(doc_id)
            m = cond_members.setdefault(
                key, ClusterMember(value=name, count=0, sample_chunk_ids=[]),
            )
            m.count += 1
            if len(m.sample_chunk_ids) < SAMPLE_CHUNK_IDS_PER_MEMBER:
                m.sample_chunk_ids.append(chunk_id)

    # ── Cluster per kind ─────────────────────────────────────────────────
    drug_clusters = cluster_unknown_entities(
        list(drug_members.values()),
        kind="drug",
        fuzz_threshold=fuzz_threshold,
        cosine_threshold=cosine_threshold,
    )
    cond_clusters = cluster_unknown_entities(
        list(cond_members.values()),
        kind="condition",
        fuzz_threshold=fuzz_threshold,
        cosine_threshold=cosine_threshold,
    )
    report.clusters_drug = len(drug_clusters)
    report.clusters_condition = len(cond_clusters)

    # Populate source_doc_ids per cluster.
    for cluster in (*drug_clusters, *cond_clusters):
        doc_set: set[str] = set()
        for member in cluster.members:
            doc_set.update(value_to_doc_ids[f"{cluster.kind}::{member.value.lower()}"])
        cluster.source_doc_ids = sorted(doc_set)

    # ── Insert into taxonomy_suggestions (idempotent by sorted member tuple) ──
    existing_pending = _load_pending_member_signatures(engine)

    inserted = 0
    skipped = 0
    for cluster in (*drug_clusters, *cond_clusters):
        signature = (cluster.kind, _cluster_signature(cluster))
        if signature in existing_pending:
            skipped += 1
            continue
        _insert_suggestion(
            engine,
            cluster=cluster,
            source_run_id=source_run_id,
        )
        inserted += 1
    report.suggestions_inserted = inserted
    report.suggestions_skipped_duplicate = skipped

    report.duration_seconds = time.perf_counter() - t0
    report.finished_at = datetime.now(tz=timezone.utc).isoformat()
    logger.info(
        "Mining done — scanned %s chunks, %s drug unknowns, %s cond unknowns; "
        "%s clusters total; inserted %s, skipped-dup %s; %.2fs",
        report.chunks_scanned,
        report.drug_values_unknown,
        report.condition_values_unknown,
        report.clusters_drug + report.clusters_condition,
        report.suggestions_inserted,
        report.suggestions_skipped_duplicate,
        report.duration_seconds,
    )
    return report


def _cluster_signature(cluster: Cluster) -> str:
    """Sorted-tuple of lowercased member values — stable across runs."""
    return ",".join(sorted(m.value.lower() for m in cluster.members))


def _load_pending_member_signatures(engine: Engine) -> set[tuple[str, str]]:
    """Existing pending rows' (kind, signature) — used for de-dup."""
    with engine.connect() as conn:
        rows = conn.execute(
            sql_text(
                "SELECT kind, cluster_members "
                "FROM taxonomy_suggestions "
                "WHERE status = 'pending'",
            ),
        ).all()
    out: set[tuple[str, str]] = set()
    for row in rows:
        kind = row[0]
        members = _coerce(row[1]) or []
        values = sorted(
            ((m.get("value") or "").lower() for m in members if m.get("value")),
        )
        out.add((kind, ",".join(values)))
    return out


def _insert_suggestion(
    engine: Engine,
    *,
    cluster: Cluster,
    source_run_id: UUID | None,
) -> None:
    members_payload = [
        {
            "value": m.value,
            "count": m.count,
            "sample_chunk_ids": m.sample_chunk_ids,
        }
        for m in cluster.members
    ]
    if engine.dialect.name == "sqlite":
        params = {
            "kind": cluster.kind,
            "members": json.dumps(members_payload),
            "suggested": cluster.suggested_canonical,
            "source_run_id": str(source_run_id) if source_run_id else None,
            "source_doc_ids": json.dumps(cluster.source_doc_ids),
        }
        sql = (
            "INSERT INTO taxonomy_suggestions "
            "(kind, cluster_members, suggested_canonical, source_run_id, source_doc_ids) "
            "VALUES (:kind, :members, :suggested, :source_run_id, :source_doc_ids)"
        )
    else:
        params = {
            "kind": cluster.kind,
            "members": json.dumps(members_payload),
            "suggested": cluster.suggested_canonical,
            "source_run_id": source_run_id,
            "source_doc_ids": json.dumps(cluster.source_doc_ids),
        }
        sql = (
            "INSERT INTO taxonomy_suggestions "
            "(kind, cluster_members, suggested_canonical, source_run_id, source_doc_ids) "
            "VALUES (:kind, CAST(:members AS jsonb), :suggested, :source_run_id, CAST(:source_doc_ids AS jsonb))"
        )
    with engine.begin() as conn:
        conn.execute(sql_text(sql), params)


# ── Auto-archive sweep (Sprint 5 step 14) ────────────────────────────────────


def archive_stale_suggestions(engine: Engine, *, older_than_days: int = 60) -> int:
    """Move pending suggestions older than N days to status='archived'.

    Called at the start of every mine() (cheap one-shot) so the queue
    stays tidy without a separate Celery beat job. Curators can manually
    un-archive via PATCH if a stale suggestion turns out to be useful.

    Returns the row count moved.
    """
    if engine.dialect.name == "sqlite":
        sql = (
            "UPDATE taxonomy_suggestions "
            "SET status='archived' "
            "WHERE status='pending' "
            "AND created_at <= datetime('now', :days)"
        )
        params = {"days": f"-{older_than_days} days"}
    else:
        sql = (
            "UPDATE taxonomy_suggestions "
            "SET status='archived' "
            "WHERE status='pending' "
            "AND created_at <= now() - (:days * interval '1 day')"
        )
        params = {"days": older_than_days}
    with engine.begin() as conn:
        result = conn.execute(sql_text(sql), params)
        return int(result.rowcount or 0)
