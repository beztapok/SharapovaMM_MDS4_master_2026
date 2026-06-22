"""Sprint 1: tests for the soft-fallback JSON parse in describe_structured.

These tests do NOT call AWS Bedrock — they mock describe_image so we can
exercise just the JSON-extraction + validation logic. The VLM is invoked
elsewhere in production; here we focus on the contract:

  * Valid JSON with valid inner schema → result.structure is the dict.
  * Valid JSON with structure=null → result.structure is None (narrative kept).
  * Invalid JSON (text) → result.structure is None (narrative = raw text).
  * Valid JSON wrapped in ```json fences → still parsed.
  * Valid JSON with invalid inner schema → result.structure is None (logged warning).
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from vetdoc.infrastructure.vlm.bedrock_client import (
    BedrockVLMClient,
    VLMResult,
    _extract_json_object,
)


# ───────────────────── _extract_json_object ─────────────────────


def test_extract_json_plain():
    out = _extract_json_object('{"a": 1, "b": "x"}')
    assert out == {"a": 1, "b": "x"}


def test_extract_json_from_markdown_fence():
    text = 'Sure, here you go:\n```json\n{"narrative": "ok", "structure": null}\n```'
    out = _extract_json_object(text)
    assert out == {"narrative": "ok", "structure": None}


def test_extract_json_from_bare_fence():
    text = 'preamble\n```\n{"x": 42}\n```\ntrailing text'
    out = _extract_json_object(text)
    assert out == {"x": 42}


def test_extract_json_balanced_block_with_chatter():
    text = 'I think the answer is {"narrative": "fine"} and nothing else.'
    out = _extract_json_object(text)
    assert out == {"narrative": "fine"}


def test_extract_json_returns_none_on_plain_text():
    assert _extract_json_object("This image shows a cat sleeping.") is None


def test_extract_json_returns_none_on_empty():
    assert _extract_json_object("") is None
    assert _extract_json_object("   \n  ") is None


def test_extract_json_returns_none_on_non_object_json():
    """Top-level array is not what our prompt asks for — reject."""
    assert _extract_json_object('["a", "b"]') is None
    assert _extract_json_object('"just a string"') is None


def test_extract_json_handles_nested_objects():
    text = '{"outer": {"inner": {"deep": [1, 2, 3]}}, "k": null}'
    out = _extract_json_object(text)
    assert out is not None
    assert out["outer"]["inner"]["deep"] == [1, 2, 3]


# ───────────────────── describe_structured (mocked) ─────────────────────


def _make_client() -> BedrockVLMClient:
    return BedrockVLMClient(
        enabled=True,
        model_id="google.gemma-3-27b-it",
        region="us-east-1",
        max_tokens=2000,
        timeout_seconds=30,
    )


def _mock_describe(description: str) -> VLMResult:
    return VLMResult(
        description=description,
        model_id="google.gemma-3-27b-it",
        input_tokens=100,
        output_tokens=200,
        stop_reason="end_turn",
        latency_seconds=1.5,
        cost_usd=0.0001,
    )


def test_describe_structured_happy_path_decision_tree(monkeypatch):
    """VLM returns a clean JSON object → result.structure populated."""
    client = _make_client()

    raw = (
        '{"narrative": "Numbered protocol...", '
        '"structure": {"kind": "decision_tree", "data": {'
        '"topic": "deworming", "root_node_id": 1, '
        '"nodes": [{"id": 1, "question": "indoor?", "yes": "A", "no": "B"}], '
        '"outcomes": ['
        '{"id": "A", "label": "Group A", "summary": "1-2/yr"}, '
        '{"id": "B", "label": "Group B", "summary": "4/yr"}'
        ']}}}'
    )
    with patch.object(client, "describe_image", return_value=_mock_describe(raw)):
        out = client.describe_structured(image=None, kind="decision_tree")  # type: ignore[arg-type]

    assert out.structure is not None
    assert out.structure["kind"] == "decision_tree"
    assert len(out.structure["data"]["outcomes"]) == 2
    assert out.description == "Numbered protocol..."


def test_describe_structured_vlm_says_not_applicable(monkeypatch):
    """VLM emits structure: null → soft fallback to narrative-only, no warning."""
    client = _make_client()
    raw = '{"narrative": "This is just a photo of a cat.", "structure": null}'

    with patch.object(client, "describe_image", return_value=_mock_describe(raw)):
        out = client.describe_structured(image=None, kind="decision_tree")  # type: ignore[arg-type]

    assert out.structure is None
    assert out.description == "This is just a photo of a cat."


def test_describe_structured_invalid_json(monkeypatch, caplog):
    """VLM returns plain text → soft fallback, warning logged."""
    client = _make_client()
    raw = "Here is the description: it shows a dog walking outside."

    with patch.object(client, "describe_image", return_value=_mock_describe(raw)):
        out = client.describe_structured(image=None, kind="procedure")  # type: ignore[arg-type]

    assert out.structure is None
    # The raw text is preserved as description so the narrative chunk still
    # has useful content.
    assert "dog walking outside" in out.description


def test_describe_structured_json_with_invalid_inner_schema(monkeypatch, caplog):
    """VLM gives JSON but inner data violates schema → soft fallback."""
    client = _make_client()
    # `procedure` with empty steps list — min_length=1 violation in the schema.
    raw = (
        '{"narrative": "Some procedure description...", '
        '"structure": {"kind": "procedure", "data": {'
        '"topic": "x", "steps": []'  # invalid: must be at least 1 step
        '}}}'
    )
    with patch.object(client, "describe_image", return_value=_mock_describe(raw)):
        out = client.describe_structured(image=None, kind="procedure")  # type: ignore[arg-type]

    assert out.structure is None
    assert "Some procedure description" in out.description


def test_describe_structured_fence_wrapped_json(monkeypatch):
    """Gemma habit: wrap JSON in ```json fences. We tolerate it."""
    client = _make_client()
    raw = (
        "```json\n"
        '{"narrative": "ok", '
        '"structure": {"kind": "matrix", "data": {'
        '"topic": "interactions", "row_axis": "drug A", "col_axis": "drug B", '
        '"cells": [{"row": "a", "col": "b", "value": "safe"}]'
        '}}}\n'
        "```"
    )
    with patch.object(client, "describe_image", return_value=_mock_describe(raw)):
        out = client.describe_structured(image=None, kind="matrix")  # type: ignore[arg-type]

    assert out.structure is not None
    assert out.structure["kind"] == "matrix"


def test_describe_structured_preserves_token_metrics(monkeypatch):
    """Tokens, cost, latency from underlying call must survive the wrapper."""
    client = _make_client()
    raw = '{"narrative": "x", "structure": null}'
    mock = VLMResult(
        description=raw,
        model_id="google.gemma-3-27b-it",
        input_tokens=1234,
        output_tokens=5678,
        stop_reason="end_turn",
        latency_seconds=2.71,
        cost_usd=0.005,
    )
    with patch.object(client, "describe_image", return_value=mock):
        out = client.describe_structured(image=None, kind="differential")  # type: ignore[arg-type]

    assert out.input_tokens == 1234
    assert out.output_tokens == 5678
    assert out.latency_seconds == 2.71
    assert out.cost_usd == 0.005


def test_describe_structured_unknown_kind_raises():
    """Asking for a non-existent kind → KeyError (caller bug, not VLM noise)."""
    client = _make_client()
    with pytest.raises(KeyError):
        # We don't even reach the VLM — get_structured_prompt_for_kind explodes.
        client.describe_structured(image=None, kind="anatomical_atlas")  # type: ignore[arg-type]


# ───────────────────── prompt sanity ─────────────────────


# ───────────────────── classify_region (auto-detect Step 1) ─────────────────────


def test_classify_region_happy_path_high_confidence(monkeypatch):
    """VLM returns a clean classification → kind/confidence/reason propagated."""
    client = _make_client()
    raw = (
        '{"kind": "geographic_distribution", "confidence": "high", '
        '"reason": "Map of Europe with shaded regions and legend"}'
    )
    with patch.object(client, "describe_image", return_value=_mock_describe(raw)):
        out = client.classify_region(image=None)  # type: ignore[arg-type]

    assert out["kind"] == "geographic_distribution"
    assert out["confidence"] == "high"
    assert "shaded regions" in out["reason"]
    # Meta carries the VLM cost for audit
    assert out["_meta"]["model_id"] == "google.gemma-3-27b-it"
    assert out["_meta"]["input_tokens"] == 100


def test_classify_region_invalid_json_falls_back_to_unknown(monkeypatch):
    """Non-JSON output → unknown/low (NOT a raise)."""
    client = _make_client()
    with patch.object(client, "describe_image",
                      return_value=_mock_describe("I see a flowchart here.")):
        out = client.classify_region(image=None)  # type: ignore[arg-type]

    assert out["kind"] == "unknown"
    assert out["confidence"] == "low"
    assert "parseable" in out["reason"].lower()


def test_classify_region_unknown_kind_falls_back(monkeypatch):
    """VLM returns valid JSON but with a kind we don't support → unknown."""
    client = _make_client()
    raw = '{"kind": "anatomical_atlas", "confidence": "high", "reason": "..."}'
    with patch.object(client, "describe_image", return_value=_mock_describe(raw)):
        out = client.classify_region(image=None)  # type: ignore[arg-type]

    assert out["kind"] == "unknown"
    assert out["confidence"] == "low"
    assert "anatomical_atlas" in out["reason"]


def test_classify_region_normalizes_confidence(monkeypatch):
    """Invalid confidence values get normalized to 'low' (safe default)."""
    client = _make_client()
    raw = '{"kind": "picture", "confidence": "very_sure", "reason": "x"}'
    with patch.object(client, "describe_image", return_value=_mock_describe(raw)):
        out = client.classify_region(image=None)  # type: ignore[arg-type]

    assert out["kind"] == "picture"
    assert out["confidence"] == "low"  # invalid → low


def test_classify_region_accepts_all_valid_kinds():
    """The classifier must recognize every kind from our 14-value catalog
    (13 content kinds + 'unknown'). This locks the regression case where
    a new kind gets added to prompts but forgotten in classify_region."""
    client = _make_client()
    valid_kinds = [
        "paragraph", "table", "section_header", "document_index",
        "flowchart", "chart", "picture",
        "procedure", "matrix", "conditional_dosing", "differential",
        "correlation", "life_cycle", "geographic_distribution",
        "unknown",
    ]
    for kind in valid_kinds:
        raw = f'{{"kind": "{kind}", "confidence": "high", "reason": "x"}}'
        with patch.object(client, "describe_image",
                          return_value=_mock_describe(raw)):
            out = client.classify_region(image=None)  # type: ignore[arg-type]
        assert out["kind"] == kind, (
            f"Classifier rejected valid kind {kind!r} — did you add it to the "
            f"prompt but forget to extend the valid_kinds set in "
            f"classify_region()?"
        )


def test_all_structured_prompts_exist():
    """One prompt per kind, no missing entries."""
    from vetdoc.infrastructure.vlm.prompts import get_structured_prompt_for_kind

    kinds = ["decision_tree", "procedure", "matrix",
             "conditional_dosing", "differential", "correlation"]
    for k in kinds:
        prompt = get_structured_prompt_for_kind(k)
        assert prompt
        # Each prompt must mention its kind name so the schema reference
        # in the body matches what we validate against.
        assert k in prompt
        # All prompts must instruct the model about the null fallback.
        assert "null" in prompt.lower()
