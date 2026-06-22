"""Phase 3 Sprint 1 — CLI wrapper for the relations auto-tagger.

Bulk LLM pass that fills `chunk_metadata.{drugs, conditions, relations}` for
``validation_status='approved'`` chunks whose ``relations`` is empty.

Usage (run inside agent-api container so paths and creds line up):

  docker compose exec -T agent-api uv run python /app/agent/scripts/auto_tag_relations.py --dry-run
  docker compose exec -T agent-api uv run python /app/agent/scripts/auto_tag_relations.py
  docker compose exec -T agent-api uv run python /app/agent/scripts/auto_tag_relations.py --document-id <uuid> --limit 20
  docker compose exec -T agent-api uv run python /app/agent/scripts/auto_tag_relations.py --force --limit 5

Flags:
  --document-id UUID  Limit to one document. Omit for full corpus.
  --dry-run           Project cost, report counts, don't call Bedrock.
  --limit N           Cap chunks processed (testing).
  --force             Reprocess chunks even if relations non-empty.
  --max-cost-usd X    Override $5.0 default safety cap.

Cost: ~$0.001 per chunk at default rates (Haiku 4.5 us. profile).
A full pass over 370 chunks projects to ~$0.85, runs ~6 minutes.

Output: machine-readable JSON report on stdout and persisted updates in
``chunk_metadata`` (drugs/conditions/relations columns).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from uuid import UUID

import boto3
from sqlalchemy import create_engine

# Inside the agent-api container the bind mounts land at /app/scripts
# (this file) + /app/agent/src + /app/backend/src. uv venv adds the
# editable installs to sys.path but only if the venv was kicked off
# inside the package roots — for a free-floating script we add the
# paths defensively.
for candidate in (Path("/app/agent/src"), Path("/app/backend/src")):
    if candidate.exists() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from vetdoc_agent.application.auto_tag_relations import (  # noqa: E402
    MODEL_ID,
    auto_tag_relations,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Bulk LLM tagger for chunk_metadata.relations. "
            "Reads approved chunks, asks Bedrock Haiku 4.5 to extract "
            "drugs / conditions / relations, validates against closed enums, "
            "persists to Postgres."
        ),
    )
    parser.add_argument("--document-id", type=str, default=None, help="UUID; omit for full corpus")
    parser.add_argument("--dry-run", action="store_true", help="Project cost, no Bedrock calls")
    parser.add_argument("--limit", type=int, default=None, help="Cap chunks processed")
    parser.add_argument("--force", action="store_true", help="Reprocess already-tagged chunks")
    parser.add_argument("--max-cost-usd", type=float, default=None,
                        help="Override cap (default: AUTO_TAG_MAX_COST_USD env or 5.0)")
    parser.add_argument("--quiet", action="store_true", help="Suppress per-chunk progress lines")
    parser.add_argument("--report-path", type=str, default=None,
                        help="Optional: write JSON report to this path in addition to stdout")
    return parser.parse_args()


def _on_progress(i: int, total: int, row: dict, *, status: str, extracted: dict | None = None) -> None:
    if status == "error":
        print(f"  [{i:>3}/{total}] ✗ ERROR", file=sys.stderr)
        return
    drugs = len(extracted["drugs"]) if extracted else 0
    cond = len(extracted["conditions"]) if extracted else 0
    rel = len(extracted["relations"]) if extracted else 0
    tag = f"d={drugs} c={cond} r={rel}"
    snippet = row["text"][:48].replace("\n", " ")
    print(f"  [{i:>3}/{total}] {tag:<15} {snippet!r}", file=sys.stderr)


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(levelname)s %(name)s %(message)s",
    )
    args = _parse_args()

    db_url = os.environ.get("DATABASE_URL_SYNC")
    if not db_url:
        print("ERROR: DATABASE_URL_SYNC env var required", file=sys.stderr)
        return 2

    max_cost = args.max_cost_usd
    if max_cost is None:
        max_cost = float(os.environ.get("AUTO_TAG_MAX_COST_USD", "5.0"))

    aws_region = os.environ.get("AWS_REGION", "us-east-1")
    print(
        f"=== auto_tag_relations ===\n"
        f"  model:          {MODEL_ID}\n"
        f"  aws_region:     {aws_region}\n"
        f"  document_id:    {args.document_id or '(full corpus)'}\n"
        f"  dry_run:        {args.dry_run}\n"
        f"  force:          {args.force}\n"
        f"  limit:          {args.limit}\n"
        f"  max_cost_usd:   ${max_cost:.2f}",
        file=sys.stderr,
    )

    engine = create_engine(db_url, future=True)
    bedrock = boto3.client("bedrock-runtime", region_name=aws_region)

    try:
        report = auto_tag_relations(
            engine=engine,
            bedrock_client=bedrock,
            document_id=UUID(args.document_id) if args.document_id else None,
            limit=args.limit,
            dry_run=args.dry_run,
            force=args.force,
            max_cost_usd=max_cost,
            on_progress=None if args.quiet else _on_progress,
        )
    except RuntimeError as exc:
        print(f"\nABORT: {exc}", file=sys.stderr)
        return 3

    report_dict = report.as_dict()
    # warnings list separately — could be long, not in summary stdout.
    if report.warnings:
        # First 10 warnings to stderr, full list to optional file.
        head = report.warnings[:10]
        print("\nWarnings (first 10):", file=sys.stderr)
        for w in head:
            print(f"  - {w}", file=sys.stderr)
        if len(report.warnings) > 10:
            print(f"  ... and {len(report.warnings) - 10} more", file=sys.stderr)

    print("\n=== Summary ===", file=sys.stderr)
    for k, v in report_dict.items():
        print(f"  {k:<28} {v}", file=sys.stderr)

    # Machine-readable JSON on stdout
    print(json.dumps({"summary": report_dict, "warnings": report.warnings}, indent=2))

    if args.report_path:
        Path(args.report_path).write_text(
            json.dumps({"summary": report_dict, "warnings": report.warnings}, indent=2)
        )
        print(f"Report saved: {args.report_path}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
