"""Phase 4 Sprint 4 — seed a fixture conflict for e2e tests.

Usage (run inside agent-api or backend container):
    python3 /app/scripts/seed_e2e_conflict.py [--status pending|auto_resolved]

Picks any document with ≥ 2 chunks (we need two distinct chunk_ids for the
existing+incoming sides — FK to chunks(id)). Re-runs are safe because the
seed uses unique entity_key suffixed with a millisecond timestamp.

Prints the inserted conflict id to stdout so the e2e runner can grab it.

Spec ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 4 step 9.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from uuid import UUID

import psycopg


def _dsn() -> str:
    # Same env-var contract as Alembic (DATABASE_URL_SYNC). Strip the
    # SQLAlchemy driver suffix — psycopg's connect() wants the bare libpq
    # form (postgresql://user:pass@host/db).
    sync = os.environ.get("DATABASE_URL_SYNC")
    if sync:
        return sync.replace("+psycopg", "").replace("+psycopg2", "")
    async_url = os.environ.get("DATABASE_URL", "")
    return async_url.replace("+asyncpg", "")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--status",
        choices=["pending", "auto_resolved"],
        default="pending",
        help="Initial status — pending (HITL queue) or auto_resolved (muted).",
    )
    args = parser.parse_args()

    severity = "HITL_REQUIRED" if args.status == "pending" else "AUTO_RESOLVED"

    with psycopg.connect(_dsn()) as conn:
        with conn.cursor() as cur:
            # Pick a doc that has at least 2 chunks — we need 2 distinct ids
            # to satisfy the chunks FK on both sides.
            cur.execute(
                """
                SELECT d.id, array_agg(c.id ORDER BY c.id)
                FROM documents d
                JOIN chunks c ON c.document_id = d.id
                GROUP BY d.id
                HAVING COUNT(c.id) >= 2
                ORDER BY d.created_at DESC
                LIMIT 1
                """,
            )
            row = cur.fetchone()
            if row is None:
                print("ERR: no document with ≥ 2 chunks available", file=sys.stderr)
                return 1
            doc_id: UUID = row[0]
            chunk_ids: list[UUID] = row[1][:2]

            stamp = int(time.time() * 1000)
            entity_key = f"e2e-fixture-{stamp}"
            target_key = f"e2e-target-{stamp}"

            cur.execute(
                """
                INSERT INTO conflict_reviews (
                    type, severity,
                    entity_label, entity_key, relation_type,
                    target_label, target_key,
                    existing_doc_id, existing_chunk_id, existing_props,
                    incoming_doc_id, incoming_chunk_id, incoming_props,
                    status
                )
                VALUES (
                    %s, %s,
                    %s, %s, %s,
                    %s, %s,
                    %s, %s, %s::jsonb,
                    %s, %s, %s::jsonb,
                    %s
                )
                RETURNING id
                """,
                (
                    "dose",
                    severity,
                    "drug",
                    entity_key,
                    "DOSED_FOR_SPECIES",
                    "condition",
                    target_key,
                    str(doc_id),
                    str(chunk_ids[0]),
                    '{"dose_value": 10, "dose_unit": "mg/kg"}',
                    str(doc_id),
                    str(chunk_ids[1]),
                    '{"dose_value": 30, "dose_unit": "mg/kg"}',
                    args.status,
                ),
            )
            new_id = cur.fetchone()[0]
            conn.commit()
            print(new_id)
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
