"""Bedrock LLM client — Claude Haiku 4.5 via Converse API.

Why direct boto3 instead of langchain-aws ChatBedrock:
  * Phase 1 already uses boto3 for VLM (same auth path, same region).
  * langchain-aws adds dependency surface and a leaky abstraction over
    Converse — we lose token-level usage detail in some versions.
  * For Sprint 2 we only need sync + iterator-streaming; Sprint 4 wires
    the iterator to FastAPI StreamingResponse without LC overhead.

Returns structured `LLMResult` so the validate node + agent_queries
log can capture cost / latency / token counts uniformly.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Iterator

import boto3
from botocore.config import Config as BotoConfig

from vetdoc_agent.config import get_settings

logger = logging.getLogger(__name__)


# Bedrock pricing (per 1M tokens) — duplicated from llm_benchmark.py so the
# agent can self-cost without importing the benchmark module. Update on
# model switch via spec.md §6.2 fallback ladder.
_HAIKU_PRICE = {
    "us.anthropic.claude-haiku-4-5-20251001-v1:0": (0.25, 1.25),
}


@dataclass
class LLMResult:
    """Sync invocation result."""

    text: str
    input_tokens: int
    output_tokens: int
    latency_seconds: float
    stop_reason: str
    model_id: str
    cost_usd: float = 0.0

    @property
    def is_truncated(self) -> bool:
        """True if Bedrock hit max_tokens — answer likely incomplete.
        Validate node treats this as a soft failure (regenerate with
        higher cap OR truncate cleanly)."""
        return self.stop_reason == "max_tokens"


@lru_cache(maxsize=1)
def get_bedrock_runtime():
    """Singleton Bedrock-runtime client. boto3 clients are thread-safe."""
    settings = get_settings()
    return boto3.client(
        "bedrock-runtime",
        region_name=settings.aws_region,
        config=BotoConfig(
            read_timeout=settings.agent_llm_timeout_seconds,
            connect_timeout=10,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


def _compute_cost(model_id: str, in_tok: int, out_tok: int) -> float:
    pricing = _HAIKU_PRICE.get(model_id)
    if not pricing:
        return 0.0
    in_p, out_p = pricing
    return (in_tok / 1_000_000) * in_p + (out_tok / 1_000_000) * out_p


def invoke(
    *,
    system_prompt: str,
    user_message: str,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> LLMResult:
    """Synchronous Converse call — returns full response once complete.

    Used by Sprint 2 endpoint (no streaming yet — Sprint 4 wires SSE).
    Raises any boto3 exception unchanged so the validate node can decide
    refusal vs retry per error type.
    """
    settings = get_settings()
    model_id = settings.agent_llm_model_id
    max_tokens = max_tokens or settings.agent_llm_max_tokens
    temperature = temperature if temperature is not None else settings.agent_llm_temperature

    client = get_bedrock_runtime()
    t0 = time.perf_counter()
    resp = client.converse(
        modelId=model_id,
        system=[{"text": system_prompt}],
        messages=[{"role": "user", "content": [{"text": user_message}]}],
        inferenceConfig={
            "maxTokens": max_tokens,
            "temperature": temperature,
        },
    )
    latency = time.perf_counter() - t0

    text = "".join(
        b.get("text", "")
        for b in resp.get("output", {}).get("message", {}).get("content", [])
    )
    usage = resp.get("usage", {})
    in_tok = usage.get("inputTokens", 0)
    out_tok = usage.get("outputTokens", 0)
    cost = _compute_cost(model_id, in_tok, out_tok)
    stop = resp.get("stopReason", "unknown")

    logger.info(
        "llm.invoke: in=%d out=%d %.2fs $%.4f stop=%s",
        in_tok, out_tok, latency, cost, stop,
    )
    return LLMResult(
        text=text,
        input_tokens=in_tok,
        output_tokens=out_tok,
        latency_seconds=latency,
        stop_reason=stop,
        model_id=model_id,
        cost_usd=cost,
    )


def stream(
    *,
    system_prompt: str,
    user_message: str,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> Iterator[dict]:
    """ConverseStream generator — yields dicts:
        {"type": "delta", "text": "..."}
        {"type": "done", "usage": {...}, "stop_reason": "...", "latency": ...}

    Sprint 4 wires this to FastAPI StreamingResponse (SSE format). Until
    then it's available for unit / integration tests that want to assert
    progressive token arrival.
    """
    settings = get_settings()
    model_id = settings.agent_llm_model_id
    max_tokens = max_tokens or settings.agent_llm_max_tokens
    temperature = temperature if temperature is not None else settings.agent_llm_temperature

    client = get_bedrock_runtime()
    t0 = time.perf_counter()
    resp = client.converse_stream(
        modelId=model_id,
        system=[{"text": system_prompt}],
        messages=[{"role": "user", "content": [{"text": user_message}]}],
        inferenceConfig={
            "maxTokens": max_tokens,
            "temperature": temperature,
        },
    )
    final_usage: dict = {}
    final_stop: str = "unknown"
    for event in resp["stream"]:
        if "contentBlockDelta" in event:
            delta = event["contentBlockDelta"]["delta"]
            text = delta.get("text", "")
            if text:
                yield {"type": "delta", "text": text}
        elif "messageStop" in event:
            final_stop = event["messageStop"].get("stopReason", "unknown")
        elif "metadata" in event:
            final_usage = event["metadata"].get("usage", {})

    latency = time.perf_counter() - t0
    in_tok = final_usage.get("inputTokens", 0)
    out_tok = final_usage.get("outputTokens", 0)
    yield {
        "type": "done",
        "usage": {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
        },
        "stop_reason": final_stop,
        "latency_seconds": latency,
        "model_id": model_id,
        "cost_usd": _compute_cost(model_id, in_tok, out_tok),
    }
