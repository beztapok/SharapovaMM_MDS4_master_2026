"""One-shot script: LLM auto-tag species for chunks where
`chunk_metadata.species = []`.

Why this exists: when a corpus is pushed without per-chunk metadata
review, all chunks land in Chroma with `species_csv=""` — and Phase 2's
species-filtered retrieval returns 0 results for any species hint.
Manual MetadataEditor work scales poorly past ~50 chunks; bulk LLM
tagging gets the corpus to a usable state for ~$0.03/book.

Uses the same Bedrock Haiku 4.5 we selected for Phase 2 (spec.md §6 Q2)
so behaviour stays consistent end-to-end.

Behaviour:
  * Pulls every chunk for the given document_id whose species is empty.
  * For each chunk, asks Haiku to pick 0..N species from the closed
    taxonomy (or "none" if the chunk isn't species-specific).
  * Validates the LLM output strictly against `taxonomy.VALID_SPECIES`
    — invalid tokens are dropped, "none" → empty array (safe default).
  * Writes back via UPDATE chunk_metadata SET species = ARRAY[...].
  * Prints per-chunk decisions + final tally.

Usage:
  docker compose cp scripts/auto_tag_species.py backend:/tmp/
  docker compose exec backend uv run python /tmp/auto_tag_species.py \\
      --document-id c8333f56-d222-46dd-921e-b834640f6512
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

import boto3
from sqlalchemy import create_engine, text as sql_text

# ── Reuse Phase 1 taxonomy as source of truth ────────────────────────────────
sys.path.insert(0, "/app/src")  # backend src path inside container
from vetdoc.domain.taxonomy import VALID_SPECIES  # noqa: E402

MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"

# Closed-set species list rendered for the prompt.
SPECIES_LIST_STR = ", ".join(VALID_SPECIES)

PROMPT_TEMPLATE = """You are tagging a veterinary-textbook chunk with the animal species it applies to.

Allowed species (closed list — use ONLY these exact strings):
{species_list}

Special rules:
  - If the chunk applies to multiple species, return a comma-separated list.
  - If the chunk is not species-specific (general concept, procedure that
    applies regardless of species, table headers, taxonomy diagrams) — return
    EXACTLY the string `none`.
  - DO NOT invent species not in the list above (e.g. "fox" → return `none`
    since fox is not in our pet-focused taxonomy).
  - DO NOT include any other text, reasoning, or punctuation — only the
    comma-separated list OR the literal string `none`.

Chunk heading path: {heading_path}
Chunk content_type: {content_type}

Chunk text:
{chunk_text}

Species:"""


def build_prompt(text: str, heading_path: str, content_type: str) -> str:
    # Truncate the body — Haiku context is fine but per-call cost scales
    # linearly. Most chunks are <500 tokens; cap at 1200 chars for safety
    # (long structured chunks may need more).
    body = text[:1200] + ("\n…(truncated)" if len(text) > 1200 else "")
    return PROMPT_TEMPLATE.format(
        species_list=SPECIES_LIST_STR,
        heading_path=heading_path or "(none)",
        content_type=content_type,
        chunk_text=body,
    )


def parse_species_response(raw: str) -> list[str]:
    """Strict parse: closed-set validation, drop unknowns silently."""
    if not raw:
        return []
    line = raw.strip().split("\n")[0].strip().rstrip(".")
    if line.lower() == "none":
        return []
    parts = [p.strip().lower() for p in line.split(",") if p.strip()]
    out: list[str] = []
    for p in parts:
        if p in VALID_SPECIES and p not in out:
            out.append(p)
    return out


def invoke_haiku(client, prompt: str) -> dict:
    """Returns {ok, text, in_tokens, out_tokens, latency_seconds, error?}."""
    t0 = time.perf_counter()
    try:
        resp = client.converse(
            modelId=MODEL_ID,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 64, "temperature": 0.0},
        )
        text = "".join(
            b.get("text", "")
            for b in resp.get("output", {}).get("message", {}).get("content", [])
        )
        usage = resp.get("usage", {})
        return {
            "ok": True,
            "text": text,
            "in_tokens": usage.get("inputTokens", 0),
            "out_tokens": usage.get("outputTokens", 0),
            "latency_seconds": time.perf_counter() - t0,
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            "latency_seconds": time.perf_counter() - t0,
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--document-id", required=True,
        help="Postgres documents.id (UUID) to tag",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print decisions without writing to DB",
    )
    parser.add_argument(
        "--limit", type=int, default=None,
        help="Cap the number of chunks processed (testing)",
    )
    args = parser.parse_args()

    db_url = os.environ["DATABASE_URL_SYNC"]
    engine = create_engine(db_url)
    bedrock = boto3.client(
        "bedrock-runtime",
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
    )

    with engine.connect() as conn:
        # heading_path + species are BOTH JSONB (Phase 1 uses JSONB for
        # all list/object metadata so it can JOIN-without-array-driver).
        # `jsonb_array_length` returns 0 for both [] and missing → safe.
        rows = conn.execute(sql_text("""
            SELECT
                c.id::text AS chunk_id,
                c.text,
                c.content_type::text,
                COALESCE(
                    (SELECT string_agg(value::text, ' > ')
                     FROM jsonb_array_elements_text(c.heading_path)),
                    ''
                ) AS heading_path,
                cm.species
            FROM chunks c
            JOIN chunk_metadata cm ON cm.chunk_id = c.id
            WHERE c.document_id = :doc_id
              AND jsonb_array_length(COALESCE(cm.species, '[]'::jsonb)) = 0
            ORDER BY c.index
        """), {"doc_id": args.document_id}).all()

    if args.limit:
        rows = rows[: args.limit]

    print(f"Found {len(rows)} chunks with empty species.")
    print(f"Bedrock model: {MODEL_ID}")
    print(f"Allowed species: {SPECIES_LIST_STR}")
    print(f"Dry-run: {args.dry_run}")
    print()

    total_in = total_out = 0
    by_species: dict[str, int] = {}
    none_count = err_count = 0
    updates: list[tuple[str, list[str]]] = []

    for i, row in enumerate(rows, 1):
        prompt = build_prompt(row.text, row.heading_path or "", row.content_type)
        result = invoke_haiku(bedrock, prompt)
        if not result["ok"]:
            err_count += 1
            print(f"  [{i:>3}/{len(rows)}] ✗ {result['error'][:80]}")
            continue
        species = parse_species_response(result["text"])
        total_in += result["in_tokens"]
        total_out += result["out_tokens"]
        if species:
            for s in species:
                by_species[s] = by_species.get(s, 0) + 1
        else:
            none_count += 1
        tag = ",".join(species) if species else "(none)"
        snippet = row.text[:60].replace("\n", " ")
        print(f"  [{i:>3}/{len(rows)}] {tag:<20} | {row.content_type[:25]:<25} | {snippet!r}")
        updates.append((row.chunk_id, species))

    # Cost estimate at Bedrock pricing
    cost = (total_in / 1_000_000) * 0.25 + (total_out / 1_000_000) * 1.25

    print()
    print("=== Summary ===")
    print(f"Processed: {len(rows)} | errors: {err_count}")
    print(f"Tokens:   in={total_in} out={total_out} | cost=${cost:.4f}")
    print(f"None-tagged: {none_count}")
    print("Species distribution:")
    for sp, n in sorted(by_species.items(), key=lambda x: -x[1]):
        print(f"  {sp:<12} {n}")

    if args.dry_run:
        print("\nDry-run — no DB writes.")
        return

    print(f"\nWriting {len(updates)} updates to chunk_metadata...")
    with engine.begin() as conn:
        for chunk_id, species in updates:
            conn.execute(sql_text("""
                UPDATE chunk_metadata
                SET species = CAST(:species AS jsonb)
                WHERE chunk_id = CAST(:chunk_id AS uuid)
            """), {"chunk_id": chunk_id, "species": json.dumps(species)})
    print("Done.")


if __name__ == "__main__":
    main()
