"""Bedrock invocation wrapper for the Phase 5 LLM Curator (Sprint 0).

Why a separate wrapper instead of importing the Phase 2 agent client:
the Phase 2 wrapper is 194 lines tied to LangGraph state, streaming
iterators, and conversation memory — none of which the curator needs.
The curator is a **synchronous, single-shot** JSON-extractor per page,
so we keep this minimal (~60 LOC) and reuse boto3 + the same AWS auth
path Phase 1 VLM and Phase 2 agent already use (plan §1 A1).

This module is the **only** place that touches Bedrock for Phase 5.
The cost gate (``core/llm_pricing``) decides whether to call it; once
called, every invocation reports input/output tokens + cost so the
caller can track running totals against the document's actual cost
budget (NFR-1 runaway protection).

INV-9 holds: this client returns *advice* — it never writes to any
``status`` / ``validation_status`` / ``approved`` field. The orchestrator
(``application/llm_curator``) stores results as `override_type="llm_verdict"`
entries which the curator can accept or override.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

# NOTE: ``boto3`` / ``botocore`` are imported LAZILY inside ``_bedrock_runtime``
# rather than at module load time. Reason: this module is part of the
# `vetdoc.workers.llm_curator_tasks` import chain registered in
# ``celery_app.include[]``. Celery imports the whole chain at worker
# startup. If any worker image (e.g. ``worker-embedding`` built before
# boto3 was added to backend pyproject) lacks boto3, the entire worker
# crashes on startup with ``ModuleNotFoundError`` — even though it
# never needs Bedrock. Lazy import keeps the module load successful
# in environments where boto3 isn't installed; the import fails only
# when ``invoke_curator`` is actually called (which is gated by INV-9
# cost-gate anyway, so a real call wouldn't fire in a misconfigured env).

from vetdoc.config import get_settings
from vetdoc.core.llm_pricing import (
    HAIKU_45_INPUT_USD_PER_TOKEN,
    HAIKU_45_OUTPUT_USD_PER_TOKEN,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CuratorInvocationResult:
    """Single Bedrock call output. Cost tracked separately from raw
    tokens so the runaway-protector (NFR-1) can compare cumulative
    spend against the document's estimate."""
    parsed_json: dict[str, Any]
    raw_text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_seconds: float
    model_id: str
    stop_reason: str


class CuratorBedrockError(RuntimeError):
    """All Bedrock-side failures wrap into this so the orchestrator can
    apply NFR-3 (page-isolated retry / heuristic fallback) uniformly."""


class CuratorJSONParseError(CuratorBedrockError):
    """Bedrock returned text that wasn't valid JSON. Raw output is
    attached for prompt-debugging — the orchestrator logs it without
    retrying (a malformed response usually means prompt issue, not
    transient flake)."""

    def __init__(self, message: str, raw_text: str) -> None:
        super().__init__(message)
        self.raw_text = raw_text


@lru_cache(maxsize=1)
def _bedrock_runtime():
    """Singleton boto3 client. boto3 docs guarantee thread-safety, and
    Celery workers reuse the connection across tasks.

    Lazy boto3 import — see module docstring for rationale (stale
    worker images / non-LLM workers don't crash on Celery startup).
    """
    import boto3  # noqa: PLC0415 — lazy by design
    from botocore.config import Config as BotoConfig  # noqa: PLC0415

    settings = get_settings()
    return boto3.client(
        "bedrock-runtime",
        region_name=settings.aws_region,
        config=BotoConfig(
            read_timeout=settings.llm_curator_timeout_seconds,
            connect_timeout=10,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


def _compute_cost_usd(input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens * HAIKU_45_INPUT_USD_PER_TOKEN
        + output_tokens * HAIKU_45_OUTPUT_USD_PER_TOKEN
    )


def invoke_curator(
    *,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int | None = None,
) -> CuratorInvocationResult:
    """Single Bedrock Converse call returning parsed JSON.

    The curator prompts (FR-1..FR-4) all instruct the model to return
    JSON only — no markdown fences, no preamble. If the response isn't
    parseable JSON, raises ``CuratorJSONParseError`` with raw text
    attached so the orchestrator can log + mark page failed (NFR-3)
    without crashing the whole pass.

    Temperature is fixed at 0 (NFR-5 reproducibility).

    Args:
        system_prompt: Role/instruction text. Includes few-shot
            examples per ``curator_prompts.PROMPT_*_V1``.
        user_prompt: Document-specific content (page elements, heading
            context). Token budget for this part lives in the
            estimator — caller should keep it ≤ ~10k tokens.
        max_tokens: Output cap. Defaults to settings.llm_curator_max_tokens
            (4000) — enough for ~50-element verdict batches.

    Raises:
        CuratorJSONParseError: model output wasn't JSON.
        CuratorBedrockError: Bedrock 5xx / network / timeout after retries.
    """
    settings = get_settings()
    runtime = _bedrock_runtime()
    model_id = settings.llm_curator_model_id
    max_tok = max_tokens or settings.llm_curator_max_tokens

    started = time.perf_counter()
    try:
        response = runtime.converse(
            modelId=model_id,
            system=[{"text": system_prompt}],
            messages=[
                {
                    "role": "user",
                    "content": [{"text": user_prompt}],
                }
            ],
            inferenceConfig={
                "maxTokens": max_tok,
                "temperature": 0.0,
            },
        )
    except Exception as e:  # boto3 wraps everything — keep broad to catch all.
        raise CuratorBedrockError(f"Bedrock invocation failed: {e}") from e
    latency = time.perf_counter() - started

    usage = response.get("usage", {}) or {}
    input_tokens = int(usage.get("inputTokens", 0))
    output_tokens = int(usage.get("outputTokens", 0))
    stop_reason = response.get("stopReason", "unknown")

    output = response.get("output", {}).get("message", {}).get("content", [])
    if not output:
        raise CuratorBedrockError(
            f"Bedrock returned no content (stop_reason={stop_reason}, "
            f"input={input_tokens}, output={output_tokens})"
        )
    raw_text = output[0].get("text", "").strip()

    # Strip occasional Markdown fences the model adds despite instructions.
    if raw_text.startswith("```"):
        # Drop first line (``` or ```json) and trailing ```
        lines = raw_text.split("\n")
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        raw_text = "\n".join(lines).strip()

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as e:
        raise CuratorJSONParseError(
            f"Bedrock output not parseable as JSON: {e}",
            raw_text=raw_text,
        ) from e

    cost = _compute_cost_usd(input_tokens, output_tokens)

    logger.info(
        "curator invoke: model=%s input_tokens=%d output_tokens=%d "
        "cost=$%.4f latency=%.2fs stop_reason=%s",
        model_id, input_tokens, output_tokens, cost, latency, stop_reason,
    )

    return CuratorInvocationResult(
        parsed_json=parsed,
        raw_text=raw_text,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost,
        latency_seconds=latency,
        model_id=model_id,
        stop_reason=stop_reason,
    )
