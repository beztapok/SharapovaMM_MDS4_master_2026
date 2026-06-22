"""Phase 4 Sprint 5 — yearly flatten of taxonomy_aliases_dynamic → static PR diff.

Prints Python dict entries ready to be pasted into
``apps/backend/src/vetdoc/domain/taxonomy.py``. Print-only — never
mutates the DB or the source file. The curator copies the output into
a PR, the static seed grows by N entries, and the overlay rows can
optionally be cleared by running ``DELETE FROM taxonomy_aliases_dynamic
WHERE raw_value IN (...)`` after the PR merges (the script prints the
matching DELETE snippet too).

Run:
    docker compose exec -T agent-api uv run python /app/scripts/flatten_dynamic_aliases.py

Optional flags:
    --kind drug|condition   restrict output to one kind
    --since YYYY-MM-DD      only include aliases approved after this date
                            (default: emits ALL overlay rows)

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10 Governance.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 5 step 15.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime

import psycopg


def _dsn() -> str:
    """Same DSN-normalization trick as scripts/seed_e2e_conflict.py
    (psycopg.connect doesn't speak SQLAlchemy's `+psycopg` driver suffix)."""
    sync = os.environ.get("DATABASE_URL_SYNC")
    if sync:
        return sync.replace("+psycopg", "").replace("+psycopg2", "")
    async_url = os.environ.get("DATABASE_URL", "")
    return async_url.replace("+asyncpg", "")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--kind",
        choices=["drug", "condition"],
        default=None,
        help="restrict to one kind (default: emit both)",
    )
    parser.add_argument(
        "--since",
        type=str,
        default=None,
        help="ISO date — only aliases approved after this date",
    )
    args = parser.parse_args()

    where_clauses = []
    params: dict[str, object] = {}
    if args.kind:
        where_clauses.append("kind = %(kind)s")
        params["kind"] = args.kind
    if args.since:
        try:
            datetime.fromisoformat(args.since)
        except ValueError:
            print(
                f"ERR: --since must be ISO format (got {args.since!r})",
                file=sys.stderr,
            )
            return 1
        where_clauses.append("created_at >= %(since)s")
        params["since"] = args.since
    where_sql = " WHERE " + " AND ".join(where_clauses) if where_clauses else ""

    with psycopg.connect(_dsn()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT kind, raw_value, canonical, created_at "
                "FROM taxonomy_aliases_dynamic" + where_sql + " "
                "ORDER BY kind, canonical, raw_value",
                params,
            )
            rows = cur.fetchall()

    if not rows:
        print("# No overlay rows to flatten.")
        return 0

    # Bucket by kind.
    drug_rows: list[tuple[str, str, str]] = []
    cond_rows: list[tuple[str, str, str]] = []
    for kind, raw, canonical, _created_at in rows:
        triple = (kind, raw, canonical)
        if kind == "drug":
            drug_rows.append(triple)
        else:
            cond_rows.append(triple)

    print("# ============================================================")
    print(f"# Phase 4 Sprint 5 — overlay flatten ({len(rows)} aliases)")
    from datetime import timezone
    print(f"# Generated: {datetime.now(tz=timezone.utc).isoformat()}")
    if args.since:
        print(f"# Filter: created_at >= {args.since}")
    if args.kind:
        print(f"# Filter: kind = {args.kind}")
    print("# ============================================================")
    print()
    print("# Paste the dict entries below into the matching dict in:")
    print("#   apps/backend/src/vetdoc/domain/taxonomy.py")
    print("# Then run scripts/sync-taxonomy.py to regenerate the frontend mirror.")
    print()

    if drug_rows:
        print("# --- Add to DRUG_ALIASES: ---")
        for _, raw, canonical in drug_rows:
            print(f'    "{raw}": "{canonical}",')
        print()

    if cond_rows:
        print("# --- Add to CONDITION_ALIASES: ---")
        for _, raw, canonical in cond_rows:
            print(f'    "{raw}": "{canonical}",')
        print()

    # And the matching DELETE for after the PR merges.
    print("# --- After the PR merges, clear the overlay rows: ---")
    print("# DELETE FROM taxonomy_aliases_dynamic WHERE (kind, raw_value) IN (")
    for i, (kind, raw, _, _) in enumerate(rows):
        comma = "," if i < len(rows) - 1 else ""
        print(f"#   ('{kind}', '{raw}'){comma}")
    print("# );")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
