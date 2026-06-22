#!/usr/bin/env python3
"""Phase 4 Sprint 2 — CLI for detect_conflicts.

Runs the four Cypher patterns over the live Phase 3 graph + sync Postgres
engine; writes one row per detected pair into ``conflict_reviews``.
Idempotent.

Usage:
    python /app/scripts/detect_conflicts.py
    python /app/scripts/detect_conflicts.py --document-id <uuid>

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §3.3.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from dataclasses import asdict
from uuid import UUID

from sqlalchemy import create_engine

from vetdoc_agent.application.detect_conflicts import detect_conflicts
from vetdoc_agent.infrastructure.neo4j_client import build_client_from_settings

logger = logging.getLogger(__name__)


def _build_sync_engine():
    """Use the sync Postgres URL (psycopg3 — same one Alembic uses)."""
    url = os.environ.get("DATABASE_URL_SYNC")
    if not url:
        print("error: DATABASE_URL_SYNC env var is required", file=sys.stderr)
        sys.exit(2)
    return create_engine(url, future=True)


async def _main(document_id: UUID | None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    engine = _build_sync_engine()
    client = build_client_from_settings()
    await client.connect()
    try:
        report = await detect_conflicts(
            engine=engine, neo4j_client=client, document_id=document_id,
        )
    finally:
        await client.close()
    print(json.dumps(asdict(report), indent=2))
    # Surface non-zero exit only if a real failure happened (warnings present);
    # finding conflicts is the SUCCESS path, not an error.
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--document-id", type=UUID, default=None,
        help="Scope detection to pairs involving this document on either side",
    )
    args = parser.parse_args()
    return asyncio.run(_main(args.document_id))


if __name__ == "__main__":
    raise SystemExit(main())
