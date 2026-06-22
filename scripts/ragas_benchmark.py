"""Phase 3 Sprint 5 — RAGAS Faithfulness benchmark CLI.

Runs each golden Q&A across the three retrieval modes (vector / graph /
hybrid) and scores Faithfulness via a Bedrock Haiku judge. Writes a
``scripts/ragas_summary_{tag}.md`` defence-ready report.

Usage (inside agent-api container):

  docker compose exec -T agent-api uv run python /app/scripts/ragas_benchmark.py --tag baseline
  docker compose exec -T agent-api uv run python /app/scripts/ragas_benchmark.py --tag hybrid-tune-A --modes hybrid
  docker compose exec -T agent-api uv run python /app/scripts/ragas_benchmark.py --tag smoke --limit 2

Flags:
  --tag NAME                Label for the run; goes into the output filename.
  --modes vector,graph,hybrid  Comma-separated. Default = all three.
  --golden-path PATH        Default /app/scripts/phase3_golden_qa.jsonl.
  --limit N                 Cap first N queries (smoke / dry runs).
  --max-cost-usd X          Hard cap; abort the run if projected > X.

Cost: ~$0.013/run per (query, mode) at Haiku 4.5 pricing. Full 27 × 3 ≈
$1 per benchmark. Spec NFR-2 cap: ≤ $1/run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

import boto3
import httpx

# Inside agent-api container — bind-mounted paths.
for candidate in (Path("/app/agent/src"), Path("/app/backend/src")):
    if candidate.exists() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from vetdoc_agent.application.ragas_runner import (  # noqa: E402
    GoldenQuery,
    build_markdown_summary,
    load_golden_qa,
    parse_faithfulness_score,
    run_benchmark,
)

logger = logging.getLogger(__name__)

AGENT_URL = os.environ.get("AGENT_URL", "http://localhost:8002")
JUDGE_MODEL_ID = os.environ.get(
    "RAGAS_JUDGE_MODEL_ID",
    "us.anthropic.claude-haiku-4-5-20251001-v1:0",
)

# Bedrock Haiku 4.5 pricing (input / output per million tokens, USD).
JUDGE_PRICE_INPUT_PER_MTOK = 1.0
JUDGE_PRICE_OUTPUT_PER_MTOK = 5.0


JUDGE_PROMPT_TEMPLATE = """You are evaluating a RAG agent's response for FAITHFULNESS — the
fraction of factual claims in the answer that are directly supported by
the retrieved CONTEXT.

Definition (RAGAS): Faithfulness = (number of claims supported by context)
/ (total number of claims in the answer). Range [0.0, 1.0]. Higher is
better; 1.0 means every claim is grounded; 0.0 means no claim is
grounded.

Special cases:
  - If the answer is a refusal ("information not available") and the
    context indeed lacks the answer → score 1.0 (honest refusal is
    faithful).
  - If the answer adds claims NOT supported by context → score the
    fraction that IS supported.
  - If the answer cites a chunk that does not actually contain the
    claim → that claim is UNSUPPORTED.

Output strictly:
{{"faithfulness": <float in [0,1]>, "reasoning": "<one-sentence explanation>"}}

---
QUESTION: {question}

ANSWER: {answer}

CONTEXT (retrieved passages, separated by ---):
{contexts}

JSON output only:"""


# ── Agent invoker (real HTTP) ──────────────────────────────────────────────


async def agent_invoker(query: str, mode: str) -> dict:
    """POST /api/agent/query and shape the result for run_benchmark.

    Iteration 1 fix — full chunk text for the judge. Agent /query
    response carries only 200-char text_preview per chunk; RAGAS
    Faithfulness needs the FULL chunk to fairly score "is this claim
    supported by this context". We re-pull the chunk ids from Chroma.
    """
    payload = {"query": query, "retrieval_mode": mode, "output_language": "uk"}
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(f"{AGENT_URL}/api/agent/query", json=payload)
    resp.raise_for_status()
    data = resp.json()

    chunk_ids = [r["chunk_id"] for r in (data.get("retrieved") or []) if r.get("chunk_id")]
    contexts = _pull_full_chunks(chunk_ids) if chunk_ids else []

    llm_meta = data.get("llm_meta") or {}
    return {
        "answer": data.get("answer") or "",
        "contexts": contexts,
        "refused": bool(data.get("refused", False)),
        "refusal_reason": data.get("refusal_reason"),
        "intent": (data.get("retrieval_meta") or {}).get("query_intent") or "factual",
        "latency_ms": (data.get("retrieval_meta") or {}).get("latency_ms") or 0,
        "cost_usd": float(llm_meta.get("cost_usd") or 0.0),
    }


def _pull_full_chunks(chunk_ids: list[str]) -> list[str]:
    """Reach into Chroma for the full document text of each chunk_id.

    Cached at module level — Chroma client init is ~200ms.
    """
    global _CHROMA_COLLECTION
    if _CHROMA_COLLECTION is None:
        from vetdoc_agent.core.retriever import get_chroma_collection
        _CHROMA_COLLECTION = get_chroma_collection()
    raw = _CHROMA_COLLECTION.get(ids=chunk_ids, include=["documents"])
    docs_by_id = dict(zip(raw.get("ids") or [], raw.get("documents") or []))
    return [docs_by_id.get(cid) or "" for cid in chunk_ids]


_CHROMA_COLLECTION = None


# ── Bedrock judge ──────────────────────────────────────────────────────────


def _make_bedrock_client():
    aws_region = os.environ.get("AWS_REGION", "us-east-1")
    return boto3.client("bedrock-runtime", region_name=aws_region)


_BEDROCK = _make_bedrock_client()


def judge_invoker_sync(question: str, answer: str, contexts: list[str]) -> tuple[float | None, float]:
    """Single Bedrock Haiku Converse call. Returns (score, cost_usd).

    Score = None on parse failure (which the runner treats as
    unscored — doesn't crash the batch).
    """
    contexts_joined = "\n---\n".join(contexts) if contexts else "(no context)"
    prompt = JUDGE_PROMPT_TEMPLATE.format(
        question=question[:600],
        answer=answer[:1500],
        contexts=contexts_joined[:6000],
    )
    t0 = time.perf_counter()
    resp = _BEDROCK.converse(
        modelId=JUDGE_MODEL_ID,
        messages=[{"role": "user", "content": [{"text": prompt}]}],
        inferenceConfig={"maxTokens": 256, "temperature": 0.0},
    )
    text_out = "".join(
        b.get("text", "")
        for b in resp.get("output", {}).get("message", {}).get("content", [])
    )
    usage = resp.get("usage", {})
    cost = (
        (int(usage.get("inputTokens", 0)) / 1_000_000) * JUDGE_PRICE_INPUT_PER_MTOK
        + (int(usage.get("outputTokens", 0)) / 1_000_000) * JUDGE_PRICE_OUTPUT_PER_MTOK
    )
    elapsed = time.perf_counter() - t0
    score = parse_faithfulness_score(text_out)
    logger.debug(
        "judge: score=%s cost=%.4f elapsed=%.2fs (q=%r)",
        score, cost, elapsed, question[:60],
    )
    return score, cost


async def judge_invoker(question: str, answer: str, contexts: list[str]) -> tuple[float | None, float]:
    """Async wrapper — Bedrock boto3 is sync, run in executor."""
    return await asyncio.get_running_loop().run_in_executor(
        None, judge_invoker_sync, question, answer, contexts,
    )


# ── CLI ────────────────────────────────────────────────────────────────────


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "RAGAS Faithfulness benchmark for Phase 3 GraphRAG agent. "
            "Outputs scripts/ragas_summary_{tag}.md + raw JSON dump."
        ),
    )
    parser.add_argument("--tag", required=True, help="Label for output files")
    parser.add_argument(
        "--modes", default="vector,graph,hybrid",
        help="Comma-separated retrieval modes (default: all three)",
    )
    parser.add_argument(
        "--golden-path", default="/app/scripts/phase3_golden_qa.jsonl",
        help="Path to golden Q&A jsonl",
    )
    parser.add_argument(
        "--limit", type=int, default=None,
        help="Cap first N queries (smoke / dry runs)",
    )
    parser.add_argument(
        "--max-cost-usd", type=float, default=2.0,
        help="Hard cap on total cost; abort before run if estimate exceeds",
    )
    parser.add_argument(
        "--reports-dir", default="/app/scripts",
        help="Where to write {tag}.md + raw json",
    )
    return parser.parse_args()


def _project_cost(n_queries: int, n_modes: int) -> float:
    """Rough estimate: each (q, mode) → 1 agent call (~$0.005) + 1 judge call (~$0.003)."""
    return n_queries * n_modes * (0.005 + 0.003)


async def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(levelname)s %(name)s %(message)s",
    )
    args = _parse_args()

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    queries = load_golden_qa(Path(args.golden_path))
    if args.limit:
        queries = queries[: args.limit]

    projected = _project_cost(len(queries), len(modes))
    print(
        f"=== ragas_benchmark tag={args.tag} ===\n"
        f"  queries:        {len(queries)}\n"
        f"  modes:          {modes}\n"
        f"  judge_model:    {JUDGE_MODEL_ID}\n"
        f"  projected_cost: ~${projected:.4f} (cap ${args.max_cost_usd:.2f})",
        file=sys.stderr,
    )
    if projected > args.max_cost_usd:
        print(
            f"ABORT: projected ${projected:.4f} > cap ${args.max_cost_usd:.2f}. "
            f"Lower --limit or raise --max-cost-usd.",
            file=sys.stderr,
        )
        return 3

    t0 = time.perf_counter()
    report = await run_benchmark(
        queries=queries,
        modes=modes,
        agent_invoker=agent_invoker,
        judge_invoker=judge_invoker,
        tag=args.tag,
    )
    elapsed = time.perf_counter() - t0

    # Persist markdown summary + raw JSON dump.
    reports_dir = Path(args.reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)
    md = build_markdown_summary(report.results, tag=args.tag, total_cost_usd=report.total_cost_usd)
    (reports_dir / f"ragas_summary_{args.tag}.md").write_text(md, encoding="utf-8")
    (reports_dir / f"ragas_results_{args.tag}.json").write_text(
        json.dumps(
            {
                "tag": args.tag,
                "elapsed_seconds": round(elapsed, 1),
                "total_cost_usd": round(report.total_cost_usd, 4),
                "n_results": len(report.results),
                "warnings": report.warnings,
                "results": [
                    {
                        "query_id": r.query_id, "mode": r.mode,
                        "faithfulness": r.faithfulness,
                        "latency_ms": r.latency_ms, "cost_usd": r.cost_usd,
                        "refused": r.refused, "refusal_reason": r.refusal_reason,
                        "intent": r.intent, "answer_chars": r.answer_chars,
                        "diagnostic": r.diagnostic,
                        "answer_preview": r.answer_preview,
                        "contexts_count": r.contexts_count,
                    }
                    for r in report.results
                ],
            },
            indent=2, ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print(
        f"\n=== Summary ===\n"
        f"  elapsed:    {elapsed:.1f}s\n"
        f"  total_cost: ${report.total_cost_usd:.4f}\n"
        f"  n_results:  {len(report.results)}\n"
        f"  warnings:   {len(report.warnings)}\n"
        f"  md:         {reports_dir / f'ragas_summary_{args.tag}.md'}\n"
        f"  json:       {reports_dir / f'ragas_results_{args.tag}.json'}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
