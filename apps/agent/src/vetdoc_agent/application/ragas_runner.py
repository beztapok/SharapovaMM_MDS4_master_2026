"""Phase 3 Sprint 5 — RAGAS Faithfulness benchmark runner.

Defence-grade evaluation of the agent's grounding across three retrieval
modes (vector / graph / hybrid). RAGAS Faithfulness asks an LLM judge,
for each retrieved-context + answer pair: "what fraction of claims in
the answer are supported by the context?"

Architecture:

  - The *runner* is pure orchestration: load golden Q&A → for each
    (query, mode) call the agent → if not refused, call the judge → tally.
  - The *judge* and *agent* are abstracted as ``async callable`` so the
    unit tests can mock them without touching Bedrock. The CLI script
    (``scripts/ragas_benchmark.py``) wires real implementations.

Why we don't use the ``ragas`` library directly:
  - RAGAS's default Bedrock support assumes ``langchain_aws.ChatBedrock``;
    we already have a direct ``boto3`` ConverseStream path in Phase 2 and
    want consistent token accounting.
  - The Faithfulness metric is a single LLM call per (query, answer,
    contexts) tuple — small enough to implement inline.
  - We keep the option to swap in ``ragas`` later by replacing the
    judge_invoker callable; the rest of the orchestration stays.

Spec refs:
  - ``specs/phase-3-graphrag-ragas/spec.md §FR-5`` (this module's contract)
  - ``specs/phase-3-graphrag-ragas/spec.md §AC-5`` (hybrid ≥ 0.93 + multi-hop delta ≥ 10pp)
  - ``specs/phase-3-graphrag-ragas/spec.md §NFR-2`` (≤ $1 per benchmark run)
"""

from __future__ import annotations

import json
import logging
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

logger = logging.getLogger(__name__)


# Closed set — mirrors core/preprocess.detect_query_intent return values.
# golden Q&A must annotate one of these so the runner can group multi_hop
# queries for the AC-5 delta calculation.
_VALID_INTENTS = {"factual", "definitional", "list", "multi_hop"}

# Diagnostic flag values — Sprint 5 introduces ``conflict`` for Phase 4
# narrative-seed queries. None means a regular golden query (counted in
# the aggregate Faithfulness).
_VALID_DIAGNOSTICS = {None, "conflict"}


# ── DTOs ────────────────────────────────────────────────────────────────────


@dataclass
class GoldenQuery:
    """One row of ``scripts/phase3_golden_qa.jsonl``."""

    id: str
    query: str
    expected_intent: str
    diagnostic: str | None = None
    # Optional human-readable rubric for /chat/logs cross-check. Not used
    # by RAGAS Faithfulness (which is LLM-judged), but written into the
    # markdown summary so reviewers can spot-check.
    expected_keywords: list[str] = field(default_factory=list)


@dataclass
class RunResult:
    """One (query, mode) row in the benchmark."""

    query_id: str
    mode: str
    faithfulness: float | None
    latency_ms: int
    cost_usd: float
    refused: bool
    intent: str
    answer_chars: int
    # Iteration 1 fix — AC-5 multi-hop delta is computed against the
    # GOLDEN set's expected_intent, not the agent's at-runtime detection.
    # Default None for backward compat with existing tests that don't
    # set the field; production runner always supplies it.
    expected_intent: str | None = None
    refusal_reason: str | None = None
    diagnostic: str | None = None
    # Optional excerpts for the markdown summary; populated by the runner.
    answer_preview: str = ""
    contexts_count: int = 0


@dataclass
class BenchmarkReport:
    tag: str
    results: list[RunResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    total_cost_usd: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag,
            "n_results": len(self.results),
            "n_warnings": len(self.warnings),
            "total_cost_usd": round(self.total_cost_usd, 4),
        }


# ── Parsing the judge response ─────────────────────────────────────────────


# JSON-fence stripper (defensive — LLMs occasionally wrap output in ```).
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
# First plausible float in the response.
_FLOAT_RE = re.compile(r"-?\d+\.\d+|-?\d+")


def parse_faithfulness_score(raw: str) -> float | None:
    r"""Extract a single Faithfulness score from the judge's text response.

    Strategy:
      1. Strip ```json fences if present.
      2. Try json.loads and read ``faithfulness`` field.
      3. Fall back to first float in the text.
      4. Clamp to [0, 1] (judges occasionally drift above/below).
      5. Return None if nothing parseable.
    """
    if not raw or not raw.strip():
        return None
    fence_match = _FENCE_RE.search(raw)
    body = fence_match.group(1).strip() if fence_match else raw.strip()

    # JSON path
    try:
        data = json.loads(body)
        if isinstance(data, dict) and "faithfulness" in data:
            return _clamp_score(float(data["faithfulness"]))
    except (json.JSONDecodeError, ValueError, TypeError):
        pass

    # First float fallback
    m = _FLOAT_RE.search(body)
    if not m:
        return None
    try:
        return _clamp_score(float(m.group(0)))
    except ValueError:
        return None


def _clamp_score(x: float) -> float:
    if x < 0.0:
        return 0.0
    if x > 1.0:
        return 1.0
    return x


# ── Aggregation ────────────────────────────────────────────────────────────


def aggregate_by_mode(results: list[RunResult]) -> dict[str, dict[str, Any]]:
    """Group by mode → {mean, stdev, n, n_scored, n_unscored, n_refused, cost_total_usd}.

    Faithfulness=None rows (judge failure, refusal) are excluded from
    mean/stdev but counted separately.
    """
    if not results:
        return {}
    by_mode: dict[str, list[RunResult]] = {}
    for r in results:
        # spec.md Sprint 5: diagnostic queries are reported separately,
        # NOT mixed into the AC-5 aggregate.
        if r.diagnostic is not None:
            continue
        by_mode.setdefault(r.mode, []).append(r)

    out: dict[str, dict[str, Any]] = {}
    for mode, rows in by_mode.items():
        scored = [r.faithfulness for r in rows if r.faithfulness is not None]
        out[mode] = {
            "n": len(rows),
            "n_scored": len(scored),
            "n_unscored": len(rows) - len(scored),
            "n_refused": sum(1 for r in rows if r.refused),
            "mean": statistics.mean(scored) if scored else None,
            "stdev": statistics.stdev(scored) if len(scored) > 1 else 0.0,
            "cost_total_usd": round(sum(r.cost_usd for r in rows), 4),
            "latency_mean_ms": int(statistics.mean(r.latency_ms for r in rows)) if rows else 0,
        }
    return out


def multi_hop_coverage_delta(results: list[RunResult]) -> dict[str, Any]:
    """AC-5 second condition: 'multi_hop coverage hybrid > vector by ≥ 10pp'.

    Coverage is computed against the GOLDEN set's ``expected_intent``
    (the stable label) so the result is reproducible across runs where
    the agent's at-runtime intent detector might evolve.

    Returns per-mode mean Faithfulness + percentage-point delta +
    passes_ac5 bool.
    """
    mh = [
        r for r in results
        if r.expected_intent == "multi_hop" and r.diagnostic is None
    ]
    vec_scored = [r.faithfulness for r in mh if r.mode == "vector" and r.faithfulness is not None]
    hyb_scored = [r.faithfulness for r in mh if r.mode == "hybrid" and r.faithfulness is not None]

    vec_mean = statistics.mean(vec_scored) if vec_scored else None
    hyb_mean = statistics.mean(hyb_scored) if hyb_scored else None

    if vec_mean is not None and hyb_mean is not None:
        delta_pp = (hyb_mean - vec_mean) * 100.0
        passes = delta_pp >= 10.0
    else:
        delta_pp = None
        passes = False

    return {
        "n_multi_hop_queries": len({r.query_id for r in mh}),
        "vector_mean": vec_mean,
        "hybrid_mean": hyb_mean,
        "delta_pp": delta_pp,
        "passes_ac5": passes,
    }


# ── Golden Q&A loader ──────────────────────────────────────────────────────


def load_golden_qa(path: Path | str) -> list[GoldenQuery]:
    """Read a jsonl file → list[GoldenQuery]. Validates schema strictly.

    Required keys: id, query, expected_intent (∈ _VALID_INTENTS).
    Optional: diagnostic ∈ _VALID_DIAGNOSTICS, expected_keywords list.
    """
    p = Path(path)
    out: list[GoldenQuery] = []
    seen_ids: set[str] = set()
    with p.open(encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no} invalid JSON: {exc.msg}") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{line_no} top-level not an object")
            for required in ("id", "query", "expected_intent"):
                if required not in row:
                    raise ValueError(f"{path}:{line_no} missing required field: {required}")
            if row["expected_intent"] not in _VALID_INTENTS:
                raise ValueError(
                    f"{path}:{line_no} invalid expected_intent {row['expected_intent']!r} "
                    f"(allowed: {sorted(_VALID_INTENTS)})"
                )
            if row["id"] in seen_ids:
                raise ValueError(f"{path}:{line_no} duplicate id: {row['id']!r}")
            seen_ids.add(row["id"])

            diagnostic = row.get("diagnostic")
            if diagnostic not in _VALID_DIAGNOSTICS:
                raise ValueError(
                    f"{path}:{line_no} invalid diagnostic {diagnostic!r} "
                    f"(allowed: {sorted(x for x in _VALID_DIAGNOSTICS if x is not None)})"
                )

            out.append(GoldenQuery(
                id=row["id"],
                query=row["query"],
                expected_intent=row["expected_intent"],
                diagnostic=diagnostic,
                expected_keywords=list(row.get("expected_keywords") or []),
            ))
    return out


# ── Orchestrator ───────────────────────────────────────────────────────────


# Type aliases for the injectable callables — keeps the unit tests free of
# Bedrock / agent infra.
AgentInvoker = Callable[[str, str], Awaitable[dict[str, Any]]]
# Judge returns (faithfulness | None, cost_usd).
JudgeInvoker = Callable[[str, str, list[str]], Awaitable[tuple[float | None, float]]]


async def run_benchmark(
    *,
    queries: list[GoldenQuery],
    modes: list[Literal["vector", "graph", "hybrid"]],
    agent_invoker: AgentInvoker,
    judge_invoker: JudgeInvoker,
    tag: str,
) -> BenchmarkReport:
    """For each (query, mode), invoke agent → if not refused, invoke judge.

    Graceful degrade — both agent AND judge failures are caught and
    recorded as warnings; the batch continues. Cost is tallied across
    every call regardless of outcome (NFR-2 visibility).
    """
    report = BenchmarkReport(tag=tag)
    for q in queries:
        for mode in modes:
            try:
                agent_resp = await agent_invoker(q.query, mode)
            except Exception as exc:  # noqa: BLE001
                report.warnings.append(
                    f"agent_error q={q.id} mode={mode}: {type(exc).__name__}: {str(exc)[:120]}"
                )
                report.results.append(RunResult(
                    query_id=q.id, mode=mode,
                    faithfulness=None,
                    latency_ms=0, cost_usd=0.0,
                    refused=True, refusal_reason="agent_error",
                    intent=q.expected_intent,
                    expected_intent=q.expected_intent,
                    answer_chars=0,
                    diagnostic=q.diagnostic,
                ))
                continue

            agent_cost = float(agent_resp.get("cost_usd") or 0.0)
            report.total_cost_usd += agent_cost

            answer = str(agent_resp.get("answer") or "")
            contexts = list(agent_resp.get("contexts") or [])
            refused = bool(agent_resp.get("refused", False))
            intent = str(agent_resp.get("intent") or q.expected_intent)

            faithfulness: float | None = None
            if not refused and answer and contexts:
                try:
                    faithfulness, judge_cost = await judge_invoker(q.query, answer, contexts)
                    report.total_cost_usd += float(judge_cost or 0.0)
                except Exception as exc:  # noqa: BLE001
                    report.warnings.append(
                        f"judge_error q={q.id} mode={mode}: {type(exc).__name__}: {str(exc)[:120]}"
                    )

            report.results.append(RunResult(
                query_id=q.id, mode=mode,
                faithfulness=faithfulness,
                latency_ms=int(agent_resp.get("latency_ms") or 0),
                cost_usd=agent_cost,
                refused=refused,
                refusal_reason=agent_resp.get("refusal_reason"),
                intent=intent,
                expected_intent=q.expected_intent,
                answer_chars=len(answer),
                diagnostic=q.diagnostic,
                answer_preview=answer[:200],
                contexts_count=len(contexts),
            ))
    return report


# ── Markdown summary writer ────────────────────────────────────────────────


def build_markdown_summary(
    results: list[RunResult],
    *,
    tag: str,
    total_cost_usd: float,
) -> str:
    """Defence-ready markdown. Sections:
      1. Header — tag, total cost, n_results
      2. Aggregate Faithfulness per mode (mean ± stdev)
      3. Acceptance verdict (AC-5: hybrid ≥ 0.93 AND multi_hop delta ≥ 10pp)
      4. Per-query × mode table
      5. Conflict diagnostics (Phase 4 narrative seed) — separate section,
         NOT mixed into the aggregate
    """
    agg = aggregate_by_mode(results)
    mh_delta = multi_hop_coverage_delta(results)

    lines: list[str] = []
    lines.append(f"# RAGAS Faithfulness benchmark — `{tag}`")
    lines.append("")
    lines.append(
        f"Total cost: **${total_cost_usd:.4f}** · "
        f"Total rows: {len(results)} · "
        f"Distinct queries: {len({r.query_id for r in results})}"
    )
    lines.append("")

    # ── Aggregate per-mode ──
    lines.append("## Aggregate Faithfulness per mode")
    lines.append("")
    lines.append("| Mode | n | n_scored | n_refused | mean | stdev | latency mean (ms) | cost ($) |")
    lines.append("|------|----|----------|-----------|------|-------|-------------------|----------|")
    for mode in ("vector", "graph", "hybrid"):
        if mode not in agg:
            continue
        a = agg[mode]
        mean = f"{a['mean']:.3f}" if a['mean'] is not None else "—"
        stdev = f"{a['stdev']:.3f}" if a.get("stdev") is not None else "—"
        lines.append(
            f"| {mode} | {a['n']} | {a['n_scored']} | {a['n_refused']} | "
            f"{mean} | {stdev} | {a['latency_mean_ms']} | "
            f"{a['cost_total_usd']:.4f} |"
        )
    lines.append("")

    # ── AC-5 verdict ──
    lines.append("## Acceptance — AC-5")
    lines.append("")
    hyb_mean = agg.get("hybrid", {}).get("mean")
    if hyb_mean is not None:
        verdict_a = "✅" if hyb_mean >= 0.93 else "❌"
        lines.append(
            f"- {verdict_a} **Faithfulness hybrid ≥ 0.93** → "
            f"actual `{hyb_mean:.3f}` (target 0.93)"
        )
    else:
        lines.append("- ❌ **Faithfulness hybrid ≥ 0.93** → no scored hybrid results")
    if mh_delta["delta_pp"] is not None:
        verdict_b = "✅" if mh_delta["passes_ac5"] else "❌"
        lines.append(
            f"- {verdict_b} **Multi-hop coverage Δ ≥ 10pp (hybrid > vector)** → "
            f"vector `{(mh_delta['vector_mean'] or 0):.3f}` vs "
            f"hybrid `{(mh_delta['hybrid_mean'] or 0):.3f}` "
            f"= Δ **{mh_delta['delta_pp']:+.1f}pp** "
            f"(target ≥ 10.0pp, n_queries={mh_delta['n_multi_hop_queries']})"
        )
    else:
        lines.append("- ❌ **Multi-hop coverage Δ** → no multi_hop scored data")
    lines.append("")

    # ── Per-query rows ──
    regular = [r for r in results if r.diagnostic is None]
    conflict = [r for r in results if r.diagnostic == "conflict"]

    lines.append("## Per-query results")
    lines.append("")
    lines.append("| Query | Mode | Intent | Faithfulness | Latency (ms) | Cost ($) | Refused |")
    lines.append("|-------|------|--------|--------------|--------------|----------|---------|")
    # Group by query_id for readability — vector / graph / hybrid in order
    by_qid: dict[str, list[RunResult]] = {}
    for r in regular:
        by_qid.setdefault(r.query_id, []).append(r)
    for qid in sorted(by_qid):
        for r in sorted(by_qid[qid], key=lambda x: x.mode):
            f = f"{r.faithfulness:.3f}" if r.faithfulness is not None else "—"
            refused = "yes" if r.refused else ""
            lines.append(
                f"| {qid} | {r.mode} | {r.intent} | {f} | {r.latency_ms} | "
                f"{r.cost_usd:.4f} | {refused} |"
            )
    lines.append("")

    # ── Conflict diagnostics ──
    if conflict:
        lines.append("## Conflict diagnostics (Phase 4 narrative seed)")
        lines.append("")
        lines.append(
            "These queries are NOT counted in the AC-5 aggregate. They document "
            "how the current agent behaves on multi-source contradictions; "
            "automated conflict resolution is Phase 4 scope "
            "(`specs/phase-4-corpus-lifecycle/spec.md`)."
        )
        lines.append("")
        lines.append("| Query | Mode | Refused | Answer preview |")
        lines.append("|-------|------|---------|----------------|")
        for r in conflict:
            preview = (r.answer_preview or "").replace("\n", " ").replace("|", "\\|")[:120]
            refused = "yes" if r.refused else ""
            lines.append(f"| {r.query_id} | {r.mode} | {refused} | {preview} |")
        lines.append("")

    return "\n".join(lines)
