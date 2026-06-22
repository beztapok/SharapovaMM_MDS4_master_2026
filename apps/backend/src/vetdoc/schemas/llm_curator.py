"""Pydantic v2 request/response models for Phase 5 LLM curator API.

Used by ``apps/backend/src/vetdoc/api/llm_curator.py``. Schema shapes
mirror the FR-8 dict layout in spec.md §FR-8 + plan.md §3.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


# Closed enum for ``documents.llm_skipped_reason``. ``None`` represents
# "not skipped" — kept separate from a string so the wire shape is
# self-documenting.
SkippedReason = Literal[
    "cost_too_high", "user_disabled", "bedrock_outage",
]

# Closed enum for the run status. Derived from doc + Celery state.
LLMCuratorRunStatus = Literal[
    "not_started", "queued", "running", "complete", "skipped", "failed",
]

CostTier = Literal["green", "amber", "red"]


class CostBreakdownPayload(BaseModel):
    """Per-pass cost breakdown surfaced to the UI tooltip."""

    role_pass_usd: float
    group_pass_usd: float
    metadata_pass_usd: float


class CostEstimateResponse(BaseModel):
    """Pre-flight cost estimate (FR-8). Pure projection — no side effects."""

    model_config = ConfigDict(extra="forbid")

    estimate_usd: float
    tier: CostTier
    pages: int
    passes: list[str]
    estimated_input_tokens: int
    estimated_output_tokens: int
    breakdown: CostBreakdownPayload
    will_auto_run: bool


class LLMCuratorStatusResponse(BaseModel):
    """Current LLM curator state for a document (UI polling target)."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    status: LLMCuratorRunStatus
    cost_estimate_usd: float | None
    cost_actual_usd: float | None
    skipped_reason: SkippedReason | None
    forced_run_at: datetime | None
    passes_completed: list[str]
    # Per-pass progress summary (null when pass has not run).
    pages_total: int | None
    pages_processed: int | None
    pages_failed: int | None


class ForceRunRequest(BaseModel):
    """UC5-8 explicit force-run payload. The confirmation_text must match
    the canonical sentence exactly — UI sends only when the user typed
    it; backend re-validates because the curator is the only audit subject.
    """

    model_config = ConfigDict(extra="forbid")

    # The estimate the curator saw when they clicked. Stored in audit
    # log; we don't re-check against the live estimate here because the
    # value the curator acknowledged is what matters legally.
    acknowledged_estimate_usd: float = Field(..., ge=0.0)
    # Exact-match guard — protects against accidental clicks. The UI's
    # button is disabled until the typed text matches this string.
    confirmation_text: str


# Exact required confirmation sentence for UC5-8. Single source of truth
# so the frontend and backend agree.
FORCE_RUN_CONFIRMATION_TEXT: str = (
    "I understand this will cost up to $50"
)


class ForceRunResponse(BaseModel):
    """202 Accepted with task ID and recorded force-run timestamp."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    task_id: str
    forced_run_at: datetime
    acknowledged_estimate_usd: float


class DismissResponse(BaseModel):
    """PATCH /dismiss confirmation."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    skipped_reason: SkippedReason


class RunNowResponse(BaseModel):
    """Sprint 4.6.3 — 202 Accepted from manual ``run-now`` trigger.

    Used when the curator wants to invoke LLM curator on a document
    whose auto-trigger was disabled (``llm_curator_enabled=False`` env)
    or where the curator previously dismissed (now wants to re-enable).
    No confirmation text needed — green/amber tiers fall under the
    standard cost gate, no $50 ceiling required.
    """

    model_config = ConfigDict(extra="forbid")

    document_id: str
    task_id: str
    estimate_usd: float
    tier: str  # "green" | "amber"
