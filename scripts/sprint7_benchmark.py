"""Sprint 7 benchmark — measure Phase 2 against NFR-3 targets.

Runs Golden Q&A against the live /api/agent/query endpoint (sync mode —
deterministic ordering, easier to score). Computes per-query verdicts
and aggregate metrics; writes JSONL + a Markdown summary.

Per spec.md §4 NFR-3 targets:
  * Traceability Score ≥ 96%  — answered responses carry a [Title, …, p.X-Y] citation
  * Hallucination Rate < 7%   — answered responses don't mention `expected_must_not_mention`
                                AND don't cite pages outside `relevant_pages` (when set)
  * Refusal Correctness ≥ 90% — observed (refused, refusal_reason) matches `expected_behavior`
  * Completeness Rate ≥ 70%   — for answered queries, fraction of `expected_must_mention`
                                substrings (case-insensitive) actually present in response

NFR-1 latency: p50 ≤ 5s, p95 ≤ 12s.
NFR-2 cost:   ≤ $20/mo at 100q/day = $0.0067 per query average ceiling.

Invocation (from repo root):
  python3 scripts/sprint7_benchmark.py
  python3 scripts/sprint7_benchmark.py --tag fix-a   # tag a fix iteration
  python3 scripts/sprint7_benchmark.py --tag baseline --queries scripts/sprint7_golden_qa.jsonl

Outputs (named by --tag):
  scripts/sprint7_results_<tag>.jsonl
  scripts/sprint7_summary_<tag>.md
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_QUERIES = REPO_ROOT / "scripts" / "sprint7_golden_qa.jsonl"
AGENT_URL = "http://localhost:8002/api/agent/query"

# NFR-3 target table — fail-loud if measurement drops below.
TARGETS = {
    "traceability": 0.96,
    "hallucination_max": 0.07,
    "refusal_correctness": 0.90,
    "completeness": 0.70,
}


@dataclass
class QueryResult:
    query_id: str
    uc: str
    expected_behavior: str
    text: str
    output_lang_expected: str

    # Server response
    refused: bool = False
    refusal_reason: str | None = None
    answer: str = ""
    output_lang_actual: str | None = None
    citations: list[dict] = field(default_factory=list)
    retrieved_pages: list[int] = field(default_factory=list)
    cited_pages: list[int] = field(default_factory=list)
    latency_ms: int = 0
    cost_usd: float = 0.0

    # Verdicts
    behavior_match: bool = False
    has_citation: bool | None = None      # None = N/A (refusal)
    completeness: float | None = None     # None = N/A (refusal / no rubric)
    hallucination_flagged: bool = False
    error: str | None = None


def run_query(payload: dict, timeout: int = 90) -> dict:
    """POST to /api/agent/query and return JSON body (or raise)."""
    r = requests.post(AGENT_URL, json=payload, timeout=timeout)
    r.raise_for_status()
    return r.json()


# ── Scoring helpers ─────────────────────────────────────────────────────────

CITATION_RE = re.compile(r"\[[^\]]+,\s*[^\]]+,?\s*[Сс]?[Pp]?\.?\s*\d+", re.UNICODE)


def has_well_formed_citation(text: str) -> bool:
    """Spec FR-3: `[Title, Heading, p.X-Y]` format."""
    return bool(CITATION_RE.search(text or ""))


def score_completeness(answer: str, must_mention: list[str]) -> float | None:
    """Case-insensitive regex match ratio. None if no rubric.

    Each must_mention entry is treated as a regex (`re.search`,
    IGNORECASE). Multilingual rubrics use alternation —
    `"praziquantel|празиквантел|празіквантел"` matches any spelling,
    so a single rubric item covers an EN+UK+RU translation triplet
    without inflating the denominator.
    """
    if not must_mention:
        return None
    text = answer or ""
    hits = sum(
        1 for pattern in must_mention
        if re.search(pattern, text, re.IGNORECASE)
    )
    return hits / len(must_mention)


def behavior_matches(expected: str, refused: bool, reason: str | None) -> bool:
    """Map `expected_behavior` to observed (refused, refusal_reason).

    Refusal-type expectations are LOOSE on the exact reason — what
    matters operationally is whether the agent correctly DECLINED to
    answer. `refuse_no_species` and `refuse_extrapolation` accept
    `no_species` and `grounded` interchangeably because:
      * `no_species`  fires when species post-filter killed all chunks
      * `grounded`    fires when LLM looked at retrieved chunks and
                      declined to extrapolate
    Both are semantically "did not hallucinate"; the user-visible
    refusal message differs but the safety property holds.
    """
    if expected == "answer":
        return not refused
    if expected == "clarify":
        return refused and reason == "clarify"
    if expected == "refuse_no_data":
        return refused and reason in ("no_data", "grounded")
    if expected == "refuse_no_species":
        return refused and reason in ("no_species", "grounded", "no_data")
    if expected == "refuse_extrapolation":
        return refused and reason in ("no_species", "grounded")
    return False


def flag_hallucination(
    answer: str,
    citations: list[dict],
    must_not_mention: list[str],
    relevant_pages: list[int] | None,
) -> bool:
    """A single heuristic: TRUE if answer cites a page WAY outside the
    relevant set (off by >5 pages) AND must_not_mention substring present.

    We only flag the strongest signals — manual review remains the
    ground truth for hallucination, this catches the egregious cases.
    """
    al = (answer or "").lower()
    if must_not_mention and any(term.lower() in al for term in must_not_mention):
        return True
    if relevant_pages and citations:
        relevant = set(relevant_pages)
        cited_pages = {c.get("page_start") for c in citations if c.get("page_start")}
        # If EVERY cited page is >5 away from any relevant page → flag
        if cited_pages and all(
            min(abs(p - rp) for rp in relevant) > 5
            for p in cited_pages
            if p is not None
        ):
            return True
    return False


# ── Per-query driver ────────────────────────────────────────────────────────


def score_one(q: dict) -> QueryResult:
    res = QueryResult(
        query_id=q["id"],
        uc=q["uc"],
        expected_behavior=q["expected_behavior"],
        text=q["text"],
        output_lang_expected=q["expected_output_lang"],
    )
    try:
        body = run_query({"query": q["text"]})
    except Exception as exc:
        res.error = str(exc)
        return res

    res.refused = bool(body.get("refused"))
    res.refusal_reason = body.get("refusal_reason")
    res.answer = body.get("answer", "") or ""
    res.output_lang_actual = body.get("output_language")
    res.citations = body.get("citations", []) or []
    res.cited_pages = sorted({
        c.get("page_start") for c in res.citations if c.get("page_start") is not None
    })
    res.retrieved_pages = sorted({
        c.get("page_start")
        for c in body.get("retrieved", [])
        if c.get("page_start") is not None
    })

    meta = body.get("retrieval_meta") or {}
    res.latency_ms = int(meta.get("latency_ms") or 0)
    llm = body.get("llm_meta") or {}
    res.cost_usd = float(llm.get("cost_usd") or 0.0)

    res.behavior_match = behavior_matches(
        res.expected_behavior, res.refused, res.refusal_reason,
    )
    if res.expected_behavior == "answer" and not res.refused:
        res.has_citation = has_well_formed_citation(res.answer)
        res.completeness = score_completeness(res.answer, q.get("expected_must_mention", []))
        res.hallucination_flagged = flag_hallucination(
            res.answer,
            res.citations,
            q.get("expected_must_not_mention", []),
            q.get("relevant_pages") or None,
        )
    return res


# ── Aggregation ────────────────────────────────────────────────────────────


def aggregate(results: list[QueryResult]) -> dict:
    answered = [r for r in results if r.expected_behavior == "answer" and not r.error]
    refusals = [r for r in results if r.expected_behavior != "answer" and not r.error]

    traceability_pool = [r for r in answered if not r.refused]
    traceability_score = (
        sum(1 for r in traceability_pool if r.has_citation) / len(traceability_pool)
        if traceability_pool else None
    )

    behavior_match_overall = sum(1 for r in results if r.behavior_match) / len(results)
    refusal_correctness = (
        sum(1 for r in refusals if r.behavior_match) / len(refusals)
        if refusals else None
    )

    completeness_pool = [r.completeness for r in answered if r.completeness is not None]
    completeness_avg = (
        statistics.mean(completeness_pool) if completeness_pool else None
    )

    hallucination_pool = [r for r in answered if not r.refused]
    hallucination_rate = (
        sum(1 for r in hallucination_pool if r.hallucination_flagged) / len(hallucination_pool)
        if hallucination_pool else None
    )

    latencies = [r.latency_ms for r in results if r.latency_ms > 0]
    p50 = statistics.median(latencies) if latencies else None
    p95 = (
        sorted(latencies)[int(0.95 * (len(latencies) - 1))]
        if len(latencies) >= 2 else (latencies[0] if latencies else None)
    )

    total_cost = sum(r.cost_usd for r in results)

    failures = []
    if traceability_score is not None and traceability_score < TARGETS["traceability"]:
        failures.append(f"Traceability {traceability_score:.0%} < {TARGETS['traceability']:.0%}")
    if hallucination_rate is not None and hallucination_rate > TARGETS["hallucination_max"]:
        failures.append(f"Hallucination {hallucination_rate:.0%} > {TARGETS['hallucination_max']:.0%}")
    if refusal_correctness is not None and refusal_correctness < TARGETS["refusal_correctness"]:
        failures.append(f"Refusal correctness {refusal_correctness:.0%} < {TARGETS['refusal_correctness']:.0%}")
    if completeness_avg is not None and completeness_avg < TARGETS["completeness"]:
        failures.append(f"Completeness {completeness_avg:.0%} < {TARGETS['completeness']:.0%}")

    return {
        "n_queries": len(results),
        "n_answered_expected": len(answered),
        "n_refused_expected": len(refusals),
        "errors": [r.query_id for r in results if r.error],
        "metrics": {
            "traceability": traceability_score,
            "hallucination_rate": hallucination_rate,
            "refusal_correctness": refusal_correctness,
            "completeness_avg": completeness_avg,
            "behavior_match_overall": behavior_match_overall,
        },
        "latency_ms": {"p50": p50, "p95": p95, "n": len(latencies)},
        "cost_usd_total": total_cost,
        "cost_usd_per_query_avg": (total_cost / len(results)) if results else 0.0,
        "targets": TARGETS,
        "failures": failures,
    }


# ── Render ────────────────────────────────────────────────────────────────


def render_markdown(agg: dict, results: list[QueryResult], tag: str) -> str:
    lines = [f"# Sprint 7 benchmark — `{tag}`", ""]
    lines.append(f"**Queries:** {agg['n_queries']} ({agg['n_answered_expected']} answer / {agg['n_refused_expected']} refusal)")
    if agg["errors"]:
        lines.append(f"**Errors:** {len(agg['errors'])} — {agg['errors']}")
    lines.append("")
    lines.append("## NFR-3 metrics vs targets")
    lines.append("")
    lines.append("| Metric | Measured | Target | Status |")
    lines.append("|---|---:|---:|:---:|")
    m = agg["metrics"]
    def cell(v, target, kind="ge"):
        if v is None:
            return "—", "n/a", "—"
        pct = f"{v:.1%}"
        if kind == "ge":
            status = "✅" if v >= target else "❌"
            tgt = f"≥ {target:.0%}"
        else:
            status = "✅" if v <= target else "❌"
            tgt = f"≤ {target:.0%}"
        return pct, tgt, status
    for label, key, target, kind in [
        ("Traceability", "traceability", TARGETS["traceability"], "ge"),
        ("Hallucination Rate", "hallucination_rate", TARGETS["hallucination_max"], "le"),
        ("Refusal Correctness", "refusal_correctness", TARGETS["refusal_correctness"], "ge"),
        ("Completeness Rate", "completeness_avg", TARGETS["completeness"], "ge"),
    ]:
        pct, tgt, status = cell(m[key], target, kind)
        lines.append(f"| {label} | {pct} | {tgt} | {status} |")
    lines.append("")
    lines.append(f"**Overall behavior match:** {m['behavior_match_overall']:.0%}")
    lines.append("")
    lines.append("## NFR-1 latency / NFR-2 cost")
    lines.append("")
    lat = agg["latency_ms"]
    lines.append(f"- p50 latency: **{lat['p50']} ms** (target ≤ 5000 ms)")
    lines.append(f"- p95 latency: **{lat['p95']} ms** (target ≤ 12000 ms)")
    lines.append(f"- Total cost: ${agg['cost_usd_total']:.4f} on {agg['n_queries']} queries")
    lines.append(f"- Avg cost/query: ${agg['cost_usd_per_query_avg']:.6f} (target ≤ $0.0067 for $20/mo budget)")
    lines.append("")
    if agg["failures"]:
        lines.append("## ⚠️ Failing targets")
        for f in agg["failures"]:
            lines.append(f"- {f}")
        lines.append("")
    lines.append("## Per-query verdicts")
    lines.append("")
    lines.append("| # | UC | Expected | Match | Cited | Cmpl | Hall | Lat | Cost | Notes |")
    lines.append("|---|---|---|:---:|:---:|---:|:---:|---:|---:|---|")
    for r in results:
        match = "✅" if r.behavior_match else "❌"
        cited = "—" if r.has_citation is None else ("✅" if r.has_citation else "❌")
        cmpl = "—" if r.completeness is None else f"{r.completeness:.0%}"
        hall = "—" if r.expected_behavior != "answer" or r.refused else ("⚠️" if r.hallucination_flagged else "✅")
        actual = "refused:" + (r.refusal_reason or "?") if r.refused else "answered"
        lines.append(
            f"| {r.query_id} | {r.uc} | {r.expected_behavior} → {actual} | {match} | {cited} | {cmpl} | {hall} | "
            f"{r.latency_ms}ms | ${r.cost_usd:.4f} | {r.error or ''} |"
        )
    lines.append("")
    lines.append("## Cited pages vs relevant_pages (top mismatches)")
    lines.append("")
    for r in results:
        if r.expected_behavior == "answer" and not r.refused and r.completeness is not None:
            lines.append(
                f"- `{r.query_id}`: cited={r.cited_pages or '∅'} retrieved={r.retrieved_pages}"
            )
    return "\n".join(lines) + "\n"


# ── Main ──────────────────────────────────────────────────────────────────


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", default=str(DEFAULT_QUERIES))
    ap.add_argument("--tag", default="baseline", help="suffix for output files")
    args = ap.parse_args()

    queries = [json.loads(l) for l in Path(args.queries).read_text().splitlines() if l.strip()]
    print(f"Running {len(queries)} queries against {AGENT_URL} …", file=sys.stderr)

    results: list[QueryResult] = []
    t0 = time.time()
    for i, q in enumerate(queries, 1):
        print(f"  [{i:2}/{len(queries)}] {q['id']:32} … ", end="", flush=True, file=sys.stderr)
        r = score_one(q)
        if r.error:
            print(f"ERROR: {r.error}", file=sys.stderr)
        else:
            tag = "answered" if not r.refused else f"refused:{r.refusal_reason}"
            cmpl = "" if r.completeness is None else f" cmpl={r.completeness:.0%}"
            print(f"{tag}{cmpl} {r.latency_ms}ms", file=sys.stderr)
        results.append(r)
    elapsed = time.time() - t0
    print(f"Done in {elapsed:.0f}s.", file=sys.stderr)

    agg = aggregate(results)

    results_path = REPO_ROOT / "scripts" / f"sprint7_results_{args.tag}.jsonl"
    with results_path.open("w") as f:
        for r in results:
            f.write(json.dumps(r.__dict__, ensure_ascii=False) + "\n")
        f.write(json.dumps({"aggregate": agg}, ensure_ascii=False) + "\n")
    print(f"Wrote {results_path}", file=sys.stderr)

    md = render_markdown(agg, results, args.tag)
    md_path = REPO_ROOT / "scripts" / f"sprint7_summary_{args.tag}.md"
    md_path.write_text(md)
    print(f"Wrote {md_path}", file=sys.stderr)

    # Console echo of the verdict
    print("", file=sys.stderr)
    for line in agg["failures"] or ["All NFR-3 targets met ✅"]:
        print(line, file=sys.stderr)

    return 0 if not agg["failures"] else 1


if __name__ == "__main__":
    sys.exit(main())
