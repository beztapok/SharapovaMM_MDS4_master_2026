"""Phase 3 Sprint 4 — integration test: hybrid vs vector on the live stack.

End-to-end against real Postgres + Chroma + Neo4j + Bedrock. Skipped
in CI by default (only runs when ``RUN_INTEGRATION_TESTS=1``) — same
pattern as the existing integration suite in apps/backend.

What we assert:
  1. ``mode=vector`` for an in-corpus UC1-like query returns chunks
     AND a non-refused response.
  2. ``mode=hybrid`` returns chunks AND a non-refused response on the
     same query.
  3. Hybrid retrieves ≥ as many distinct chunks as vector (union ≥
     vector, because we MERGE both arms).
  4. Hybrid emits retrieval_strategy="hybrid" in retrieval_meta;
     vector emits "vector".
  5. Hybrid populates ``hybrid`` audit blob with n_vector / n_graph /
     n_intersection.
"""

from __future__ import annotations

import os

import httpx
import pytest

# Sprint 4: stand-alone integration suite. Real network required.
pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_INTEGRATION_TESTS") != "1",
    reason="Set RUN_INTEGRATION_TESTS=1 to enable (requires running stack).",
)


AGENT_URL = os.environ.get("AGENT_URL", "http://localhost:8002")
# UC1-style: matches list intent ("какие препараты") which auto-routes
# to hybrid in the new Sprint 4 default. The ESCCAP corpus covers this
# query cleanly so both modes succeed (no refusal corner cases here).
QUERY = "Какие препараты использовать для дегельминтизации собак?"


async def _query(mode: str | None) -> dict:
    payload: dict = {"query": QUERY, "output_language": "uk"}
    if mode is not None:
        payload["retrieval_mode"] = mode
    async with httpx.AsyncClient(timeout=90.0) as client:
        resp = await client.post(f"{AGENT_URL}/api/agent/query", json=payload)
    resp.raise_for_status()
    return resp.json()


async def test_vector_mode_returns_chunks_and_answer():
    res = await _query("vector")
    assert res["refused"] is False, f"vector mode refused: {res.get('refusal_reason')}"
    assert len(res["retrieved"]) > 0
    assert res["retrieval_meta"]["retrieval_strategy"] == "vector"


async def test_hybrid_mode_returns_chunks_and_answer():
    res = await _query("hybrid")
    assert res["refused"] is False, f"hybrid mode refused: {res.get('refusal_reason')}"
    assert len(res["retrieved"]) > 0
    assert res["retrieval_meta"]["retrieval_strategy"] == "hybrid"


async def test_hybrid_audit_blob_present():
    res = await _query("hybrid")
    audit = res["retrieval_meta"].get("hybrid")
    assert audit is not None
    # Audit must surface counters for the defence-demo + /chat/logs UI
    assert "n_vector" in audit
    assert "n_graph" in audit
    assert "n_intersection" in audit
    assert "n_returned" in audit
    # Sanity bounds — corpus has 565 nodes, no realistic top-K > 30.
    assert audit["n_returned"] <= 30


async def test_hybrid_union_at_least_as_large_as_vector():
    """Hybrid pre-merge candidate pool should subsume vector candidates."""
    vec = await _query("vector")
    hyb = await _query("hybrid")
    n_vec = len(vec["retrieved"])
    n_hyb_input_vector = hyb["retrieval_meta"]["hybrid"]["n_vector"]
    # n_vector inside hybrid is the count BEFORE top-K cap → must be
    # ≥ the vector-mode top-K cap (default 10).
    assert n_hyb_input_vector >= min(n_vec, 10)
