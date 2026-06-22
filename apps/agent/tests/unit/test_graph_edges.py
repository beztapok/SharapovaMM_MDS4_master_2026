"""Sprint 3: conditional edges + early-exit refusal nodes.

Edges are pure functions over state; refusal nodes are state mutators.
No LangGraph compose needed for these tests — we test the building
blocks in isolation. The full graph end-to-end is exercised by the
live UC2/UC3/UC5 smoke after this module's tests pass.
"""

from __future__ import annotations

from vetdoc_agent.graph.edges import (
    after_preprocess,
    after_retrieve,
    refusal_clarify_node,
    refusal_no_data_node,
)


# ── after_preprocess ───────────────────────────────────────────────────────


def test_clarify_branch_when_needs_clarification_true():
    state = {"needs_clarification": True, "output_language": "uk"}
    assert after_preprocess(state) == "refusal_clarify"


def test_retrieve_branch_when_clarify_false():
    state = {"needs_clarification": False, "output_language": "uk"}
    assert after_preprocess(state) == "retrieve"


def test_retrieve_branch_when_clarify_key_absent():
    """Defensive default — if preprocess didn't set the flag, proceed."""
    assert after_preprocess({"output_language": "uk"}) == "retrieve"


# ── after_retrieve ─────────────────────────────────────────────────────────


def test_generate_branch_when_chunks_non_empty():
    state = {"chunks": [{"chunk_id": "c1"}]}
    assert after_retrieve(state) == "generate"


def test_refusal_branch_when_zero_chunks():
    state = {"chunks": []}
    assert after_retrieve(state) == "refusal_no_data"


def test_refusal_branch_when_chunks_key_absent():
    """Defensive — missing key treated as empty."""
    assert after_retrieve({}) == "refusal_no_data"


# ── refusal_clarify_node ───────────────────────────────────────────────────


def test_clarify_node_sets_refused_true_and_reason():
    state = {"query": "Какую дозу?", "output_language": "uk"}
    out = refusal_clarify_node(state)
    assert out["refused"] is True
    assert out["refusal_reason"] == "clarify"
    assert "Уточніть" in out["response_text"]
    assert out["citations"] == []
    assert out["grounding"]["all_grounded"] is False


def test_clarify_node_uses_en_message_for_en_output():
    state = {"query": "What dose?", "output_language": "en"}
    out = refusal_clarify_node(state)
    assert "Please clarify" in out["response_text"]


# ── refusal_no_data_node ───────────────────────────────────────────────────


def test_no_data_node_distinguishes_no_species_when_species_set():
    """Hint set but retrieval returned 0 → reason=no_species (corpus
    HAS chunks, just not for this species)."""
    state = {
        "query": "Доза для chinchilla?",
        "output_language": "uk",
        "species": "rabbit",
    }
    out = refusal_no_data_node(state)
    assert out["refused"] is True
    assert out["refusal_reason"] == "no_species"
    assert "«rabbit»" in out["response_text"]


def test_no_data_node_uses_no_data_when_species_not_set():
    """No species hint → generic no_data refusal."""
    state = {
        "query": "Як часто проводити дегельмінтизацію?",
        "output_language": "uk",
        "species": None,
    }
    out = refusal_no_data_node(state)
    assert out["refused"] is True
    assert out["refusal_reason"] == "no_data"
    # Unified no-answer copy (admissions-demo follow-up): reason code stays
    # no_data, wording is the shared call-center message with guidance.
    assert "немає інформації" in out["response_text"]
    assert "зверніться до ветеринарного лікаря" in out["response_text"]


def test_no_data_node_returns_empty_citations_and_grounding():
    state = {"query": "q", "output_language": "uk", "species": None}
    out = refusal_no_data_node(state)
    assert out["citations"] == []
    assert out["grounding"]["citation_count"] == 0
    assert out["grounding"]["all_grounded"] is False


def test_no_data_node_en_path():
    state = {"query": "Dose for chinchilla?", "output_language": "en",
             "species": "rabbit"}
    out = refusal_no_data_node(state)
    assert 'species "rabbit"' in out["response_text"]
    assert "Only a veterinarian can establish a final diagnosis" in out["response_text"]
