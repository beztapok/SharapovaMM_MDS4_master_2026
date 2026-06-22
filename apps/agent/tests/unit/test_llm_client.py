"""Sprint 2: LLM client wrapper — Bedrock Converse + ConverseStream.

We mock boto3 to keep tests fast and offline. The real wiring is
covered by the live UC1 smoke at the end of Sprint 2.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from vetdoc_agent.core.llm_client import LLMResult, _compute_cost, invoke, stream


def test_compute_cost_for_haiku():
    cost = _compute_cost(
        "us.anthropic.claude-haiku-4-5-20251001-v1:0",
        in_tok=3000, out_tok=500,
    )
    # 3M in × $0.25 / 1M + 500k out × $1.25 / 1M
    expected = (3000 / 1_000_000) * 0.25 + (500 / 1_000_000) * 1.25
    assert abs(cost - expected) < 1e-9


def test_compute_cost_for_unknown_model_returns_zero():
    """Sprint 2 only ships Haiku pricing; unknown model = 0 (Sprint 7
    fallback ladder will add entries when switching)."""
    assert _compute_cost("amazon.nova-lite-v1:0", in_tok=100, out_tok=20) == 0.0


def test_invoke_returns_structured_result_on_success():
    fake_resp = {
        "output": {"message": {"content": [{"text": "Привіт, ось відповідь."}]}},
        "usage": {"inputTokens": 1234, "outputTokens": 56},
        "stopReason": "end_turn",
    }
    fake_client = MagicMock()
    fake_client.converse.return_value = fake_resp

    with patch("vetdoc_agent.core.llm_client.get_bedrock_runtime",
               return_value=fake_client):
        result = invoke(
            system_prompt="system",
            user_message="hello",
            max_tokens=100,
            temperature=0.0,
        )

    assert isinstance(result, LLMResult)
    assert result.text == "Привіт, ось відповідь."
    assert result.input_tokens == 1234
    assert result.output_tokens == 56
    assert result.stop_reason == "end_turn"
    assert result.is_truncated is False
    assert result.cost_usd > 0  # Haiku pricing applied

    # Bedrock call shape — closed contract: system as list-of-text, no role tag.
    fake_client.converse.assert_called_once()
    call_kwargs = fake_client.converse.call_args.kwargs
    assert call_kwargs["system"] == [{"text": "system"}]
    assert call_kwargs["messages"] == [
        {"role": "user", "content": [{"text": "hello"}]}
    ]
    assert call_kwargs["inferenceConfig"]["maxTokens"] == 100


def test_invoke_flags_truncation_when_stop_reason_is_max_tokens():
    fake_resp = {
        "output": {"message": {"content": [{"text": "incomplete..."}]}},
        "usage": {"inputTokens": 100, "outputTokens": 1024},
        "stopReason": "max_tokens",
    }
    fake_client = MagicMock()
    fake_client.converse.return_value = fake_resp

    with patch("vetdoc_agent.core.llm_client.get_bedrock_runtime",
               return_value=fake_client):
        result = invoke(system_prompt="s", user_message="m")

    assert result.is_truncated is True
    assert result.stop_reason == "max_tokens"


def test_invoke_handles_empty_content_blocks():
    """Bedrock occasionally returns an empty content array (refusal /
    safety filter). The wrapper must not crash; returns empty text and
    truncated=False (stop_reason will say something useful)."""
    fake_resp = {
        "output": {"message": {"content": []}},
        "usage": {"inputTokens": 50, "outputTokens": 0},
        "stopReason": "stop_sequence",
    }
    fake_client = MagicMock()
    fake_client.converse.return_value = fake_resp

    with patch("vetdoc_agent.core.llm_client.get_bedrock_runtime",
               return_value=fake_client):
        result = invoke(system_prompt="s", user_message="m")

    assert result.text == ""
    assert result.output_tokens == 0


def test_stream_yields_deltas_then_done():
    """ConverseStream event sequence:
       contentBlockDelta {text}
       contentBlockDelta {text}
       ...
       messageStop {stopReason}
       metadata {usage}
    Our stream() generator must coalesce that into:
       {"type": "delta", "text": ...}
       {"type": "delta", "text": ...}
       {"type": "done", "usage": ..., "stop_reason": ..., ...}
    """
    events = [
        {"contentBlockDelta": {"delta": {"text": "Hel"}}},
        {"contentBlockDelta": {"delta": {"text": "lo"}}},
        {"messageStop": {"stopReason": "end_turn"}},
        {"metadata": {"usage": {"inputTokens": 100, "outputTokens": 5}}},
    ]
    fake_client = MagicMock()
    fake_client.converse_stream.return_value = {"stream": iter(events)}

    with patch("vetdoc_agent.core.llm_client.get_bedrock_runtime",
               return_value=fake_client):
        out = list(stream(system_prompt="s", user_message="m"))

    assert out[0] == {"type": "delta", "text": "Hel"}
    assert out[1] == {"type": "delta", "text": "lo"}
    final = out[2]
    assert final["type"] == "done"
    assert final["usage"] == {"input_tokens": 100, "output_tokens": 5}
    assert final["stop_reason"] == "end_turn"
    assert final["cost_usd"] > 0
    assert "latency_seconds" in final
