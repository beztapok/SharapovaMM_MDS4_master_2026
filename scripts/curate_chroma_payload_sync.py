#!/usr/bin/env python3
"""Phase 4 Sprint 3 — Bulk Chroma payload reconciler.

Finds chunks where Postgres says ``deprecated_at IS NOT NULL`` but the
Chroma payload doesn't yet have ``is_deprecated=True`` (or vice versa),
and syncs the payload to match Postgres (which is authoritative).

Used as failover safety when the API's best-effort Chroma sync fails
(network blip, Chroma restart mid-resolve, etc.) — Postgres state is
correct; this script catches the drift.

Runtime:
    docker compose exec agent-api uv run python /app/scripts/curate_chroma_payload_sync.py
        [--dry-run] [--limit N]

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-7.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 3 step 11.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass

from sqlalchemy import create_engine, text as sql_text

from vetdoc.infrastructure.chromadb_client import get_collection
from vetdoc_agent.config import get_settings
from vetdoc_agent.infrastructure.chroma_sync import (
    sync_deprecated_chunks_to_chroma,
    sync_undeprecate_chunks_to_chroma,
)

logger = logging.getLogger(__name__)


@dataclass
class ReconcileReport:
    postgres_deprecated: int = 0
    chroma_is_deprecated: int = 0
    needs_deprecate: int = 0
    needs_undeprecate: int = 0
    deprecate_updated: int = 0
    deprecate_missing: int = 0
    undeprecate_updated: int = 0
    undeprecate_missing: int = 0


def _fetch_postgres_state(engine):
    """All chunks: id + deprecated_at."""
    with engine.connect() as conn:
        rows = conn.execute(sql_text("""
            SELECT id::text AS chunk_id,
                   deprecated_at
            FROM chunks
            WHERE validation_status = 'approved'
        """)).mappings().all()
    return {r["chunk_id"]: r["deprecated_at"] for r in rows}


def _fetch_chroma_state(collection, chunk_ids):
    """For supplied ids, return {chunk_id: is_deprecated_bool} as Chroma sees."""
    if not chunk_ids:
        return {}
    # Chroma's get can be called with a large list; chunked for safety.
    BATCH = 500
    seen: dict[str, bool] = {}
    for i in range(0, len(chunk_ids), BATCH):
        batch = chunk_ids[i:i + BATCH]
        resp = collection.get(ids=batch)
        ret_ids = resp.get("ids") or []
        metas = resp.get("metadatas") or []
        for cid, meta in zip(ret_ids, metas):
            meta = meta or {}
            seen[cid] = bool(meta.get("is_deprecated", False))
    return seen


def reconcile(dry_run: bool = False, limit: int | None = None) -> ReconcileReport:
    settings = get_settings()
    sync_url = os.environ.get("DATABASE_URL_SYNC")
    if not sync_url:
        print("error: DATABASE_URL_SYNC env var required", file=sys.stderr)
        sys.exit(2)
    engine = create_engine(sync_url, future=True)
    collection = get_collection(name=settings.chroma_collection)

    report = ReconcileReport()
    pg_state = _fetch_postgres_state(engine)
    report.postgres_deprecated = sum(1 for v in pg_state.values() if v is not None)

    chunk_ids = list(pg_state.keys())
    chroma_state = _fetch_chroma_state(collection, chunk_ids)
    report.chroma_is_deprecated = sum(1 for v in chroma_state.values() if v)

    needs_deprecate: list[str] = []
    needs_undeprecate: list[str] = []
    for cid, pg_ts in pg_state.items():
        chroma_flag = chroma_state.get(cid, False)
        if pg_ts is not None and not chroma_flag:
            needs_deprecate.append(cid)
        elif pg_ts is None and chroma_flag:
            needs_undeprecate.append(cid)
    if limit is not None:
        needs_deprecate = needs_deprecate[:limit]
        needs_undeprecate = needs_undeprecate[:limit]

    report.needs_deprecate = len(needs_deprecate)
    report.needs_undeprecate = len(needs_undeprecate)

    print(
        f"Postgres deprecated={report.postgres_deprecated}, "
        f"Chroma is_deprecated={report.chroma_is_deprecated}, "
        f"need-to-deprecate-in-chroma={report.needs_deprecate}, "
        f"need-to-undeprecate-in-chroma={report.needs_undeprecate}"
    )

    if dry_run:
        print("Dry run — no Chroma writes.")
        return report

    # Apply deprecate fixes (group by deprecated_at to send one timestamp per batch).
    if needs_deprecate:
        # Group ids by their exact timestamp for accurate restoration.
        by_ts: dict[str, list[str]] = {}
        for cid in needs_deprecate:
            ts = pg_state[cid]
            key = ts.isoformat() if ts else ""
            by_ts.setdefault(key, []).append(cid)
        for iso_ts, ids in by_ts.items():
            # Re-parse iso back to datetime — chroma_sync helper writes its own.
            from datetime import datetime as _dt
            ts_obj = _dt.fromisoformat(iso_ts) if iso_ts else _dt.now()
            r = sync_deprecated_chunks_to_chroma(collection, ids, deprecated_at=ts_obj)
            report.deprecate_updated += r.updated
            report.deprecate_missing += r.missing

    if needs_undeprecate:
        r = sync_undeprecate_chunks_to_chroma(collection, needs_undeprecate)
        report.undeprecate_updated += r.updated
        report.undeprecate_missing += r.missing

    print(
        f"Done — deprecate_updated={report.deprecate_updated}, "
        f"undeprecate_updated={report.undeprecate_updated}, "
        f"missing={report.deprecate_missing + report.undeprecate_missing}"
    )
    return report


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Show drift without writing")
    parser.add_argument("--limit", type=int, default=None, help="Cap chunks per direction")
    args = parser.parse_args()
    reconcile(dry_run=args.dry_run, limit=args.limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
