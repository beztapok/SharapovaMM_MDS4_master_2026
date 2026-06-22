"""Phase 3 Sprint 2 — CLI wrapper to build the Neo4j knowledge graph.

Reads `chunk_metadata.{drugs, conditions, species, relations}` from
Postgres for every approved chunk, MERGEs entities + relationships
into Neo4j, writes a JSON snapshot. Idempotent (NFR-4).

Usage (inside agent-api container):

  docker compose exec -T agent-api uv run python /app/scripts/build_graph.py
  docker compose exec -T agent-api uv run python /app/scripts/build_graph.py --rebuild
  docker compose exec -T agent-api uv run python /app/scripts/build_graph.py --dry-run

Flags:
  --rebuild   Wipe Neo4j first (DETACH DELETE), then full build.
  --dry-run   Read Postgres, count what WOULD be written, no Neo4j writes.

Cost: zero (no LLM); time: ~30-60s for 370 chunks (NFR-4 budget).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine

# Bind-mounted sys.path entries inside the agent-api container.
for candidate in (Path("/app/agent/src"), Path("/app/backend/src")):
    if candidate.exists() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from vetdoc_agent.application.build_graph import build_graph  # noqa: E402
from vetdoc_agent.infrastructure.graph_repository import GraphRepository  # noqa: E402
from vetdoc_agent.infrastructure.neo4j_client import build_client_from_settings  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the Phase 3 knowledge graph from Postgres chunk_metadata.",
    )
    parser.add_argument("--rebuild", action="store_true",
                        help="Wipe Neo4j first, then full rebuild")
    parser.add_argument("--dry-run", action="store_true",
                        help="Count what would be written, no Neo4j changes")
    parser.add_argument("--report-path", type=str, default=None,
                        help="Optional: write JSON report to this path")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    db_url = os.environ.get("DATABASE_URL_SYNC")
    if not db_url:
        print("ERROR: DATABASE_URL_SYNC env var required", file=sys.stderr)
        return 2

    print(
        f"=== build_graph ===\n"
        f"  rebuild:  {args.rebuild}\n"
        f"  dry_run:  {args.dry_run}",
        file=sys.stderr,
    )

    engine = create_engine(db_url, future=True)
    client = build_client_from_settings()
    await client.connect()
    try:
        repo = GraphRepository(client)
        report = await build_graph(
            engine=engine,
            repo=repo,
            clear_first=args.rebuild,
            dry_run=args.dry_run,
        )
    finally:
        await client.close()

    summary = report.as_dict()
    print("\n=== Summary ===", file=sys.stderr)
    for k, v in summary.items():
        print(f"  {k:<32} {v}", file=sys.stderr)

    print(json.dumps(summary, indent=2))

    if args.report_path:
        Path(args.report_path).write_text(json.dumps(summary, indent=2))
        print(f"Report saved: {args.report_path}", file=sys.stderr)

    return 0


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(levelname)s %(name)s %(message)s",
    )
    args = _parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
