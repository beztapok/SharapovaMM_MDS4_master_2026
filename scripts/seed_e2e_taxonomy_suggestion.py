"""Phase 4 Sprint 5 — seed a pending taxonomy_suggestion for e2e tests.

Inserts one synthetic cluster directly (no mining round-trip → no e5 load).
Prints the new suggestion id to stdout so the e2e runner can grab it.

Usage:
    docker compose exec -T agent-api uv run python /app/scripts/seed_e2e_taxonomy_suggestion.py [--kind condition|drug]

Spec ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 5 step 18.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import psycopg


def _dsn() -> str:
    sync = os.environ.get("DATABASE_URL_SYNC")
    if sync:
        return sync.replace("+psycopg", "").replace("+psycopg2", "")
    async_url = os.environ.get("DATABASE_URL", "")
    return async_url.replace("+asyncpg", "")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", choices=["drug", "condition"], default="condition")
    args = parser.parse_args()

    stamp = int(time.time() * 1000)
    if args.kind == "condition":
        members = [
            {"value": f"e2e-hd-{stamp}", "count": 4, "sample_chunk_ids": []},
            {"value": f"e2e-hip-dysplasia-{stamp}", "count": 8, "sample_chunk_ids": []},
            {"value": f"e2e-canine-hd-{stamp}", "count": 2, "sample_chunk_ids": []},
        ]
        suggested = f"e2e-hip-dysplasia-{stamp}"
    else:
        members = [
            {"value": f"e2e-amox-{stamp}", "count": 5, "sample_chunk_ids": []},
            {"value": f"e2e-amoxil-{stamp}", "count": 3, "sample_chunk_ids": []},
        ]
        suggested = f"e2e-amox-{stamp}"

    with psycopg.connect(_dsn()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO taxonomy_suggestions
                  (kind, cluster_members, suggested_canonical, status, source_doc_ids)
                VALUES (%s, %s::jsonb, %s, 'pending', '[]'::jsonb)
                RETURNING id
                """,
                (args.kind, json.dumps(members), suggested),
            )
            new_id = cur.fetchone()[0]
            conn.commit()
            print(new_id)
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
