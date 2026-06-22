"""Pre-flight cost estimator for Phase 5 LLM Curator.

Spec ref: ``specs/phase-5-llm-curator/spec.md §FR-8 + §NFR-1`` (signed
off 2026-05-25).

The estimator is a **pure function** — it reads parsed document data
(page count + parsed.json text item count) and returns the expected
cost of running the full LLM curator pipeline. **Crucially, no Bedrock
API request is made here**. This file is the gatekeeper that prevents
runaway cost on very large books like *Small Animal Internal Medicine
6th ed.* (~1500 pages, multi-pass would be ~$18 without a gate).

Tiered gates (INV-9 cost-gate principle, see ``specs/invariants.md``):

  * ≤ $2.00  → **green**  : auto-run, no warnings.
  * ≤ $10.00 → **amber**  : auto-run + UI warning badge.
  * > $10.00 → **red**    : hard skip; explicit curator force-run
                            required (UC5-8). Absolute ceiling $50 even
                            when forced.

Pricing constants are hardcoded here for reproducibility. If Bedrock
prices change, bump the constants and run the regression test —
estimator accuracy (AC-9: ±20% of actual) is enforced on golden-set
benchmarks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

# ──────────────────────── Bedrock Haiku 4.5 pricing ──────────────────────────
#
# US inference profile (`us.anthropic.claude-haiku-4-5-20251001-v1:0`),
# as published by AWS Bedrock 2026-05. **Bump these constants when AWS
# changes pricing.** Each bump should be accompanied by a smoke test
# against a known book to confirm AC-9 still holds.

HAIKU_45_INPUT_USD_PER_TOKEN: float = 0.80 / 1_000_000   # $0.80 / 1M input tokens
HAIKU_45_OUTPUT_USD_PER_TOKEN: float = 4.00 / 1_000_000  # $4.00 / 1M output tokens

# ──────────────────────── Per-page batching profile ──────────────────────────
#
# Phase 5 uses per-page batching (one Bedrock call per `parse_pages` row
# × 3 passes — see plan.md §1 A3). These constants reflect typical
# token usage measured during prompt design:
#
#   * Input  : system prompt (~500) + JSON schema (~600) + page context
#              (~900) ≈ 2000 tokens per page.
#   * Output : ~30 tokens per element verdict × ~20 elements per page ≈
#              600 tokens per page.

INPUT_TOKENS_PER_PAGE: int = 2000
OUTPUT_TOKENS_PER_PAGE: int = 600

# Default multi-pass: FR-1 (role) + FR-2 (group) + FR-4 (metadata).
# FR-3 (merge hints) is sub-routed inside the group pass to avoid an
# extra API roundtrip — see plan.md §1 A3.
DEFAULT_PASSES: tuple[str, ...] = ("role", "group", "metadata")

# Tier thresholds (NFR-1).
GREEN_TIER_MAX_USD: float = 2.00
AMBER_TIER_MAX_USD: float = 10.00
# > AMBER_TIER_MAX_USD → red tier (skip unless curator force-runs).
FORCE_RUN_ABSOLUTE_CEILING_USD: float = 50.00

# Type alias for the four-state tier indicator surfaced to the UI.
CostTier = Literal["green", "amber", "red"]


@dataclass(frozen=True)
class CostBreakdown:
    """Per-pass cost breakdown, surfaced to the curator UI as a tooltip
    so they can see *why* a book is amber/red."""
    role_pass_usd: float
    group_pass_usd: float
    metadata_pass_usd: float

    @property
    def total_usd(self) -> float:
        return self.role_pass_usd + self.group_pass_usd + self.metadata_pass_usd


@dataclass(frozen=True)
class CostEstimate:
    """Full pre-flight estimate output.

    All fields are JSON-serialisable so the FR-8 endpoint
    (``GET /llm-curator/cost-estimate``) can return this directly.
    """
    estimate_usd: float
    tier: CostTier
    pages: int
    passes: tuple[str, ...]
    estimated_input_tokens: int
    estimated_output_tokens: int
    breakdown: CostBreakdown
    # Whether this document would auto-run (tier ∈ {green, amber}) or be
    # gated (tier == red). Surface this to the frontend so the UI can
    # show the right CTA without re-computing tiering.
    will_auto_run: bool

    def as_dict(self) -> dict:
        return {
            "estimate_usd": round(self.estimate_usd, 4),
            "tier": self.tier,
            "pages": self.pages,
            "passes": list(self.passes),
            "estimated_input_tokens": self.estimated_input_tokens,
            "estimated_output_tokens": self.estimated_output_tokens,
            "breakdown": {
                "role_pass_usd": round(self.breakdown.role_pass_usd, 4),
                "group_pass_usd": round(self.breakdown.group_pass_usd, 4),
                "metadata_pass_usd": round(self.breakdown.metadata_pass_usd, 4),
            },
            "will_auto_run": self.will_auto_run,
        }


def classify_tier(estimate_usd: float) -> CostTier:
    """Return the tier name for a given estimate. Pure lookup — no DB.

    Boundary semantics: ≤ thresholds (inclusive). A book that estimates
    to *exactly* $2.00 stays green; *exactly* $10.00 stays amber.
    """
    if estimate_usd <= GREEN_TIER_MAX_USD:
        return "green"
    if estimate_usd <= AMBER_TIER_MAX_USD:
        return "amber"
    return "red"


def _pass_cost_usd(pages: int) -> float:
    """Cost of a single page-batched pass over the document."""
    if pages <= 0:
        return 0.0
    input_tokens = pages * INPUT_TOKENS_PER_PAGE
    output_tokens = pages * OUTPUT_TOKENS_PER_PAGE
    return (
        input_tokens * HAIKU_45_INPUT_USD_PER_TOKEN
        + output_tokens * HAIKU_45_OUTPUT_USD_PER_TOKEN
    )


def estimate_curator_cost(
    pages: int,
    *,
    passes: tuple[str, ...] = DEFAULT_PASSES,
) -> CostEstimate:
    """Estimate full LLM curator cost for a document with ``pages`` pages.

    Pure function — **no DB writes, no API calls, no side effects**.
    Callers (cost-estimate endpoint, parsing_tasks pre-gate) decide what
    to do with the result.

    Args:
        pages: Number of `parse_pages` rows for the document (or, if
            called before persist, the count of pages from Docling
            output). Negative or zero → returns a zero estimate in the
            green tier (vacuous case, won't trigger any pass).
        passes: Which passes to estimate. Defaults to all three — FR-1
            role + FR-2 group + FR-4 metadata. Callers running only a
            single pass (e.g. for a re-run after curator override)
            should pass ``("role",)`` to get a single-pass estimate.

    Returns:
        ``CostEstimate`` with per-pass breakdown, tier label, and
        auto-run flag. JSON-serialisable via ``.as_dict()``.
    """
    if pages <= 0:
        return CostEstimate(
            estimate_usd=0.0,
            tier="green",
            pages=0,
            passes=passes,
            estimated_input_tokens=0,
            estimated_output_tokens=0,
            breakdown=CostBreakdown(0.0, 0.0, 0.0),
            will_auto_run=True,
        )

    per_pass_cost = _pass_cost_usd(pages)
    n_passes = len(passes)

    # Default 3-pass schema — distribute cost equally across role/group/metadata.
    # If caller asked for a subset, zero-out the omitted passes so the
    # breakdown stays consistent in the UI.
    role_cost = per_pass_cost if "role" in passes else 0.0
    group_cost = per_pass_cost if "group" in passes else 0.0
    metadata_cost = per_pass_cost if "metadata" in passes else 0.0
    breakdown = CostBreakdown(role_cost, group_cost, metadata_cost)

    total = breakdown.total_usd
    tier = classify_tier(total)

    return CostEstimate(
        estimate_usd=total,
        tier=tier,
        pages=pages,
        passes=passes,
        estimated_input_tokens=pages * INPUT_TOKENS_PER_PAGE * n_passes,
        estimated_output_tokens=pages * OUTPUT_TOKENS_PER_PAGE * n_passes,
        breakdown=breakdown,
        will_auto_run=(tier != "red"),
    )
