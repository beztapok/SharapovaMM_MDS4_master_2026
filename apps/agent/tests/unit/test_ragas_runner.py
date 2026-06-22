"""Phase 3 Sprint 5 — RAGAS Faithfulness runner unit tests.

Test names are requirements from ``specs/phase-3-graphrag-ragas/spec.md
§FR-5`` and ``plan.md §7.4`` (RAGAS benchmark acceptance gate). Each
test asserts one contract; the module implementation that follows must
satisfy them.

Tests cover the pure logic (parse, aggregate, markdown build, jsonl
loader) + orchestrator behavior (graceful judge failure, cost tally,
conflict diagnostic section). The RAGAS *library* itself is not
exercised — we abstract over the judge through a ``judge_invoker``
callable so the unit suite stays Bedrock-free.

Real-corpus AC-5 gate (hybrid mean Faithfulness ≥ 0.93) lives in
``tests/integration/`` and runs only with RUN_INTEGRATION_TESTS=1.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest


# ── Imports — module to be created in Step 2 ────────────────────────────────


def _import_module():
    """Lazy import — module-under-test does not exist yet on first
    write. Tests will fail at collection time until application/ragas_runner.py
    is created. That's the discipline: tests drive the API."""
    from vetdoc_agent.application import ragas_runner

    return ragas_runner


# ── parse_faithfulness_score: extracts a [0, 1] float from the judge ───────


def test_parse_faithfulness_score_extracts_decimal_from_plain_text():
    m = _import_module()
    assert m.parse_faithfulness_score("0.87") == pytest.approx(0.87)
    assert m.parse_faithfulness_score("Score: 0.95") == pytest.approx(0.95)


def test_parse_faithfulness_score_extracts_from_json_response():
    m = _import_module()
    raw = '{"faithfulness": 0.78, "reasoning": "..."}'
    assert m.parse_faithfulness_score(raw) == pytest.approx(0.78)


def test_parse_faithfulness_score_strips_markdown_fences():
    m = _import_module()
    raw = '```json\n{"faithfulness": 0.91}\n```'
    assert m.parse_faithfulness_score(raw) == pytest.approx(0.91)


def test_parse_faithfulness_score_returns_none_on_unparseable():
    m = _import_module()
    assert m.parse_faithfulness_score("") is None
    assert m.parse_faithfulness_score("no number here") is None
    assert m.parse_faithfulness_score("score is high") is None


def test_parse_faithfulness_score_clamps_outliers():
    """Defensive: judges occasionally emit 1.2 or -0.1 — clamp to [0, 1]."""
    m = _import_module()
    assert m.parse_faithfulness_score("1.5") == 1.0
    assert m.parse_faithfulness_score("-0.2") == 0.0


# ── aggregate_by_mode: mean + stdev per retrieval mode ──────────────────────


def test_aggregate_reports_mean_and_stdev_per_mode():
    """spec.md §FR-5: 'Aggregate Faithfulness per mode (mean ± stdev)'."""
    m = _import_module()
    results = [
        m.RunResult(query_id="q1", mode="vector", faithfulness=0.8, latency_ms=1000,
                   cost_usd=0.001, refused=False, intent="factual", answer_chars=300),
        m.RunResult(query_id="q1", mode="hybrid", faithfulness=0.9, latency_ms=2000,
                   cost_usd=0.002, refused=False, intent="factual", answer_chars=350),
        m.RunResult(query_id="q2", mode="vector", faithfulness=0.7, latency_ms=1100,
                   cost_usd=0.001, refused=False, intent="multi_hop", answer_chars=280),
        m.RunResult(query_id="q2", mode="hybrid", faithfulness=0.95, latency_ms=2100,
                   cost_usd=0.002, refused=False, intent="multi_hop", answer_chars=400),
    ]
    agg = m.aggregate_by_mode(results)
    assert "vector" in agg
    assert "hybrid" in agg
    assert agg["vector"]["mean"] == pytest.approx(0.75)
    assert agg["hybrid"]["mean"] == pytest.approx(0.925)
    assert agg["vector"]["n"] == 2
    assert "stdev" in agg["vector"]
    assert "cost_total_usd" in agg["vector"]
    assert agg["vector"]["cost_total_usd"] == pytest.approx(0.002)


def test_aggregate_skips_results_without_faithfulness():
    """A judge failure (faithfulness=None) shouldn't pull the mean down to 0."""
    m = _import_module()
    results = [
        m.RunResult(query_id="q1", mode="vector", faithfulness=0.8, latency_ms=1000,
                   cost_usd=0.001, refused=False, intent="factual", answer_chars=300),
        m.RunResult(query_id="q2", mode="vector", faithfulness=None, latency_ms=1100,
                   cost_usd=0.001, refused=False, intent="factual", answer_chars=0),
    ]
    agg = m.aggregate_by_mode(results)
    assert agg["vector"]["mean"] == pytest.approx(0.8)
    assert agg["vector"]["n_scored"] == 1
    assert agg["vector"]["n_unscored"] == 1


def test_aggregate_empty_input_returns_empty_dict():
    m = _import_module()
    assert m.aggregate_by_mode([]) == {}


def test_aggregate_includes_refusal_count_per_mode():
    """Refusals are NOT failures — they're a deliberate FR-2 trigger. Count
    them separately so the report shows whether modes refused different
    queries."""
    m = _import_module()
    results = [
        m.RunResult(query_id="q1", mode="vector", faithfulness=0.9, latency_ms=1000,
                   cost_usd=0.001, refused=False, intent="factual", answer_chars=300),
        m.RunResult(query_id="q2", mode="vector", faithfulness=None, latency_ms=900,
                   cost_usd=0.0005, refused=True, intent="factual", answer_chars=0,
                   refusal_reason="no_data"),
    ]
    agg = m.aggregate_by_mode(results)
    assert agg["vector"]["n_refused"] == 1


# ── Multi-hop coverage delta (AC-5) ─────────────────────────────────────────


def test_multi_hop_coverage_delta_uses_expected_intent_not_agent_detected():
    """spec.md §AC-5 + Iteration-1 fix: AC-5 aggregates by the GOLDEN
    set's expected_intent label, not the agent's at-runtime detection.

    Rationale: golden queries are LABELLED in the jsonl with the intent
    we want to measure coverage on. The agent's detect_query_intent
    may classify the same query differently at runtime (e.g. a multi-hop
    contraindication query may pattern-match as 'list' if it also
    mentions "які препарати"). The benchmark contract is stable through
    the golden label.
    """
    m = _import_module()
    results = [
        # Golden says multi_hop, agent detected list (e.g. "які препарати
        # протипоказані..." hits list pattern). Counts toward AC-5.
        m.RunResult(query_id="mh1", mode="vector", faithfulness=0.6, intent="list",
                   expected_intent="multi_hop",
                   latency_ms=0, cost_usd=0, refused=False, answer_chars=0),
        m.RunResult(query_id="mh1", mode="hybrid", faithfulness=0.95, intent="list",
                   expected_intent="multi_hop",
                   latency_ms=0, cost_usd=0, refused=False, answer_chars=0),
        # factual query — excluded from AC-5
        m.RunResult(query_id="f1", mode="vector", faithfulness=0.9, intent="factual",
                   expected_intent="factual",
                   latency_ms=0, cost_usd=0, refused=False, answer_chars=0),
        m.RunResult(query_id="f1", mode="hybrid", faithfulness=0.9, intent="factual",
                   expected_intent="factual",
                   latency_ms=0, cost_usd=0, refused=False, answer_chars=0),
    ]
    delta = m.multi_hop_coverage_delta(results)
    # Only the mh1 row (expected_intent='multi_hop') is counted.
    assert delta["vector_mean"] == pytest.approx(0.6)
    assert delta["hybrid_mean"] == pytest.approx(0.95)
    assert delta["delta_pp"] == pytest.approx(35.0)
    assert delta["passes_ac5"] is True


def test_multi_hop_coverage_delta_returns_none_when_no_multi_hop_queries():
    m = _import_module()
    results = [
        m.RunResult(query_id="f1", mode="vector", faithfulness=0.9, intent="factual",
                   expected_intent="factual",
                   latency_ms=0, cost_usd=0, refused=False, answer_chars=0),
    ]
    delta = m.multi_hop_coverage_delta(results)
    assert delta["vector_mean"] is None
    assert delta["hybrid_mean"] is None
    assert delta["passes_ac5"] is False  # cannot prove AC-5 with no data


def test_run_result_carries_expected_intent_field():
    """The orchestrator must record both the golden's expected_intent
    AND the agent's at-runtime intent so /chat/logs + summary can show
    when they diverge (= signal for prompt or pattern tuning)."""
    m = _import_module()
    r = m.RunResult(
        query_id="q", mode="vector", faithfulness=0.5,
        latency_ms=0, cost_usd=0, refused=False,
        intent="list", expected_intent="multi_hop", answer_chars=0,
    )
    assert r.expected_intent == "multi_hop"
    assert r.intent == "list"


# ── Golden Q&A jsonl loader ─────────────────────────────────────────────────


def test_load_golden_qa_validates_required_fields(tmp_path):
    m = _import_module()
    p = tmp_path / "g.jsonl"
    p.write_text(
        json.dumps({"id": "q1", "query": "Q?", "expected_intent": "factual"}) + "\n"
    )
    items = m.load_golden_qa(p)
    assert len(items) == 1
    assert items[0].id == "q1"
    assert items[0].query == "Q?"
    assert items[0].expected_intent == "factual"


def test_load_golden_qa_skips_blank_lines(tmp_path):
    m = _import_module()
    p = tmp_path / "g.jsonl"
    p.write_text(
        json.dumps({"id": "q1", "query": "Q?", "expected_intent": "factual"})
        + "\n\n   \n"
        + json.dumps({"id": "q2", "query": "Q2?", "expected_intent": "list"})
        + "\n"
    )
    items = m.load_golden_qa(p)
    assert len(items) == 2


def test_load_golden_qa_rejects_invalid_intent(tmp_path):
    """expected_intent MUST come from the closed set used by detect_query_intent.
    Catches typos in the golden set."""
    m = _import_module()
    p = tmp_path / "g.jsonl"
    p.write_text(
        json.dumps({"id": "q1", "query": "Q?", "expected_intent": "FACTUALLY_WRONG"}) + "\n"
    )
    with pytest.raises(ValueError, match="expected_intent"):
        m.load_golden_qa(p)


def test_load_golden_qa_accepts_optional_diagnostic_flag(tmp_path):
    """spec.md §FR-8 + Sprint 5 conflict diagnostic — items can carry
    diagnostic='conflict' so the markdown writer puts them in a separate
    section (NOT in AC-5 aggregate)."""
    m = _import_module()
    p = tmp_path / "g.jsonl"
    p.write_text(
        json.dumps({"id": "c1", "query": "Q?", "expected_intent": "factual",
                    "diagnostic": "conflict"}) + "\n"
    )
    items = m.load_golden_qa(p)
    assert items[0].diagnostic == "conflict"


# ── run_benchmark orchestration ─────────────────────────────────────────────


async def test_run_benchmark_invokes_agent_for_each_query_mode_pair():
    """spec.md §FR-5: 'прогоняет каждый golden query через агента 3 раза'."""
    m = _import_module()
    queries = [
        m.GoldenQuery(id="q1", query="A?", expected_intent="factual"),
        m.GoldenQuery(id="q2", query="B?", expected_intent="multi_hop"),
    ]
    invocations = []

    async def fake_agent(query: str, mode: str) -> dict:
        invocations.append((query, mode))
        return {"answer": "x", "contexts": ["c1"], "refused": False,
                "latency_ms": 100, "cost_usd": 0.001, "intent": "factual"}

    async def fake_judge(query: str, answer: str, contexts: list[str]) -> tuple[float | None, float]:
        return 0.9, 0.001

    report = await m.run_benchmark(
        queries=queries, modes=["vector", "graph", "hybrid"],
        agent_invoker=fake_agent, judge_invoker=fake_judge, tag="t",
    )
    # 2 queries × 3 modes = 6 invocations
    assert len(invocations) == 6
    assert len(report.results) == 6
    assert {(q, m_) for q, m_ in invocations} == {
        ("A?", "vector"), ("A?", "graph"), ("A?", "hybrid"),
        ("B?", "vector"), ("B?", "graph"), ("B?", "hybrid"),
    }


async def test_run_benchmark_invokes_judge_per_response():
    """spec.md §FR-5: 'На каждый ответ запускает RAGAS Faithfulness'.

    Refused responses are NOT judged (no answer to score) but still
    appear in the result list with faithfulness=None.
    """
    m = _import_module()
    judge_calls = []

    async def fake_agent(query: str, mode: str) -> dict:
        return {"answer": "valid", "contexts": ["c"], "refused": False,
                "latency_ms": 100, "cost_usd": 0.001, "intent": "factual"}

    async def fake_judge(query: str, answer: str, contexts: list[str]) -> tuple[float | None, float]:
        judge_calls.append((query, answer))
        return 0.85, 0.001

    report = await m.run_benchmark(
        queries=[m.GoldenQuery(id="q1", query="A?", expected_intent="factual")],
        modes=["vector", "hybrid"],
        agent_invoker=fake_agent, judge_invoker=fake_judge, tag="t",
    )
    assert len(judge_calls) == 2  # 1 query × 2 modes, neither refused


async def test_run_benchmark_skips_judge_on_refused_response():
    """A grounded refusal has no answer to score; faithfulness stays None.
    Phase 2's spec.md §FR-2 refusal logic is preserved end-to-end."""
    m = _import_module()
    judge_calls = []

    async def fake_agent(query: str, mode: str) -> dict:
        return {"answer": "", "contexts": [], "refused": True,
                "refusal_reason": "no_data",
                "latency_ms": 100, "cost_usd": 0.0005, "intent": "factual"}

    async def fake_judge(*args, **kwargs):
        judge_calls.append(args)
        return 0.0, 0.001

    report = await m.run_benchmark(
        queries=[m.GoldenQuery(id="q1", query="A?", expected_intent="factual")],
        modes=["vector"],
        agent_invoker=fake_agent, judge_invoker=fake_judge, tag="t",
    )
    assert judge_calls == []
    assert report.results[0].faithfulness is None
    assert report.results[0].refused is True
    assert report.results[0].refusal_reason == "no_data"


async def test_run_benchmark_continues_when_judge_throws():
    """plan.md §11 graceful-degrade pattern: judge exception → row gets
    faithfulness=None + error logged; batch does NOT crash."""
    m = _import_module()

    async def fake_agent(query: str, mode: str) -> dict:
        return {"answer": "x", "contexts": ["c"], "refused": False,
                "latency_ms": 100, "cost_usd": 0.001, "intent": "factual"}

    calls = 0

    async def flaky_judge(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("Bedrock 5xx")
        return 0.9, 0.001

    report = await m.run_benchmark(
        queries=[
            m.GoldenQuery(id="q1", query="A?", expected_intent="factual"),
            m.GoldenQuery(id="q2", query="B?", expected_intent="factual"),
        ],
        modes=["vector"],
        agent_invoker=fake_agent, judge_invoker=flaky_judge, tag="t",
    )
    assert len(report.results) == 2
    assert report.results[0].faithfulness is None
    assert report.results[1].faithfulness == pytest.approx(0.9)
    assert any("judge_error" in w for w in report.warnings)


async def test_run_benchmark_continues_when_agent_throws():
    """Agent exception is ALSO graceful — recorded as a row with
    refused=True + faithfulness=None + error captured in warnings."""
    m = _import_module()

    async def flaky_agent(query: str, mode: str) -> dict:
        raise RuntimeError("agent crash")

    async def fake_judge(*args, **kwargs):
        return 0.9, 0.001

    report = await m.run_benchmark(
        queries=[m.GoldenQuery(id="q1", query="A?", expected_intent="factual")],
        modes=["vector"],
        agent_invoker=flaky_agent, judge_invoker=fake_judge, tag="t",
    )
    assert len(report.results) == 1
    assert report.results[0].faithfulness is None
    assert any("agent_error" in w for w in report.warnings)


async def test_run_benchmark_tracks_total_cost():
    """spec.md §NFR-2: '≤ $1 per benchmark run'. Tally per-call cost so
    the runner can fail-fast or warn when the spend approaches cap."""
    m = _import_module()

    async def fake_agent(query: str, mode: str) -> dict:
        return {"answer": "x", "contexts": ["c"], "refused": False,
                "latency_ms": 100, "cost_usd": 0.005, "intent": "factual"}

    async def fake_judge(*args, **kwargs):
        return 0.9, 0.003

    report = await m.run_benchmark(
        queries=[m.GoldenQuery(id="q1", query="A?", expected_intent="factual")],
        modes=["vector", "hybrid"],
        agent_invoker=fake_agent, judge_invoker=fake_judge, tag="t",
    )
    # 2 agent calls × $0.005 + 2 judge calls × $0.003 = $0.016
    assert report.total_cost_usd == pytest.approx(0.016)


# ── Markdown summary builder ───────────────────────────────────────────────


def test_build_markdown_summary_contains_per_query_table():
    """spec.md §FR-5: 'таблица query × mode × faithfulness × latency × cost'."""
    m = _import_module()
    results = [
        m.RunResult(query_id="q1", mode="vector", faithfulness=0.8, latency_ms=1000,
                   cost_usd=0.001, refused=False, intent="factual", answer_chars=300),
        m.RunResult(query_id="q1", mode="hybrid", faithfulness=0.95, latency_ms=2000,
                   cost_usd=0.002, refused=False, intent="factual", answer_chars=350),
    ]
    md = m.build_markdown_summary(results, tag="test", total_cost_usd=0.003)
    assert "## Per-query results" in md
    assert "| q1 |" in md
    assert "vector" in md
    assert "hybrid" in md
    assert "0.80" in md or "0.8" in md
    assert "1000" in md or "1.0s" in md  # latency formatted


def test_build_markdown_summary_aggregate_section_per_mode():
    m = _import_module()
    results = [
        m.RunResult(query_id="q1", mode="vector", faithfulness=0.8, latency_ms=1000,
                   cost_usd=0.001, refused=False, intent="factual", answer_chars=300),
        m.RunResult(query_id="q2", mode="hybrid", faithfulness=0.95, latency_ms=2000,
                   cost_usd=0.002, refused=False, intent="multi_hop", answer_chars=350),
    ]
    md = m.build_markdown_summary(results, tag="test", total_cost_usd=0.003)
    assert "## Aggregate Faithfulness per mode" in md
    assert "mean" in md.lower()
    assert "stdev" in md.lower()


def test_build_markdown_summary_has_separate_conflict_diagnostic_section():
    """spec.md §0 Sprint 5: 'Reports ... отдельной секцией показывает поведение
    агента (без судебного вердикта)' for conflict diagnostic queries."""
    m = _import_module()
    results = [
        m.RunResult(query_id="reg1", mode="vector", faithfulness=0.85, latency_ms=1000,
                   cost_usd=0.001, refused=False, intent="factual", answer_chars=300,
                   diagnostic=None),
        m.RunResult(query_id="conf1", mode="vector", faithfulness=0.6, latency_ms=1100,
                   cost_usd=0.001, refused=False, intent="factual", answer_chars=350,
                   diagnostic="conflict"),
    ]
    md = m.build_markdown_summary(results, tag="test", total_cost_usd=0.002)
    assert "## Conflict diagnostics" in md
    assert "conf1" in md
    # Conflict rows MUST NOT be in the regular aggregate — the diagnostic
    # is descriptive (Phase 4 narrative seed), not measurement.
    assert "Phase 4" in md


def test_build_markdown_summary_includes_acceptance_line():
    """spec.md §AC-5: hybrid ≥ 0.93 AND multi-hop delta ≥ 10pp.
    Summary MUST surface this verdict line so reviewers can find it fast."""
    m = _import_module()
    results = [
        m.RunResult(query_id="mh1", mode="vector", faithfulness=0.7, latency_ms=1000,
                   cost_usd=0.001, refused=False, intent="multi_hop", answer_chars=300),
        m.RunResult(query_id="mh1", mode="hybrid", faithfulness=0.95, latency_ms=2000,
                   cost_usd=0.002, refused=False, intent="multi_hop", answer_chars=350),
    ]
    md = m.build_markdown_summary(results, tag="test", total_cost_usd=0.003)
    assert "AC-5" in md
    assert "Faithfulness" in md
    assert "delta" in md.lower() or "Δ" in md


def test_build_markdown_summary_includes_total_cost():
    """spec.md §NFR-2 cost cap — report includes actual spend."""
    m = _import_module()
    md = m.build_markdown_summary([], tag="test", total_cost_usd=0.42)
    assert "0.42" in md or "$0.4200" in md
