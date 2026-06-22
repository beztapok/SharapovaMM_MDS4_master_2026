"""Unit tests for Phase 5 LLM Curator pre-flight cost estimator.

Spec ref: ``specs/phase-5-llm-curator/spec.md §FR-8 + §NFR-1``.

These tests enforce the gatekeeper contract: estimator must classify
each of the 4 golden-set books into the correct tier (green/amber/red)
so the auto-run path never silently spends >$10. AC-9 (estimator
accuracy ≥ 90%) is verified by integration tests against actual Bedrock
runs — this file covers the pure-function contract only.
"""

from __future__ import annotations

import pytest

from vetdoc.core.llm_pricing import (
    AMBER_TIER_MAX_USD,
    DEFAULT_PASSES,
    FORCE_RUN_ABSOLUTE_CEILING_USD,
    GREEN_TIER_MAX_USD,
    HAIKU_45_INPUT_USD_PER_TOKEN,
    HAIKU_45_OUTPUT_USD_PER_TOKEN,
    INPUT_TOKENS_PER_PAGE,
    OUTPUT_TOKENS_PER_PAGE,
    classify_tier,
    estimate_curator_cost,
)


# ───────────────────── Tier classification (pure lookup) ─────────────────────


class TestTierClassification:
    def test_zero_cost_is_green(self):
        assert classify_tier(0.0) == "green"

    def test_below_green_max_is_green(self):
        assert classify_tier(1.99) == "green"

    def test_exact_green_max_stays_green(self):
        """Boundary: $2.00 inclusive in green."""
        assert classify_tier(GREEN_TIER_MAX_USD) == "green"

    def test_above_green_below_amber_max_is_amber(self):
        assert classify_tier(5.00) == "amber"

    def test_exact_amber_max_stays_amber(self):
        """Boundary: $10.00 inclusive in amber."""
        assert classify_tier(AMBER_TIER_MAX_USD) == "amber"

    def test_above_amber_max_is_red(self):
        """The critical case — $10.01 must trigger hard skip."""
        assert classify_tier(AMBER_TIER_MAX_USD + 0.01) == "red"

    def test_very_high_estimate_is_red(self):
        assert classify_tier(50.00) == "red"


# ───────────────── Pricing constants reflect Bedrock pricing ─────────────────


class TestPricingConstants:
    """Sanity tests on the hardcoded Bedrock Haiku 4.5 pricing — these
    constants drift if AWS changes prices. Bumping them should run AC-9
    regression."""

    def test_input_rate_is_80_cents_per_million_tokens(self):
        """$0.80 per 1M input tokens."""
        assert HAIKU_45_INPUT_USD_PER_TOKEN == pytest.approx(0.80 / 1_000_000)

    def test_output_rate_is_4_dollars_per_million_tokens(self):
        """$4.00 per 1M output tokens — 5× more expensive than input."""
        assert HAIKU_45_OUTPUT_USD_PER_TOKEN == pytest.approx(4.00 / 1_000_000)

    def test_output_is_5x_more_expensive_than_input(self):
        """Bedrock Anthropic convention. Drift means pricing model changed."""
        ratio = HAIKU_45_OUTPUT_USD_PER_TOKEN / HAIKU_45_INPUT_USD_PER_TOKEN
        assert ratio == pytest.approx(5.0)

    def test_default_passes_includes_role_group_metadata(self):
        """FR-1, FR-2, FR-4 — three default passes for full pipeline."""
        assert set(DEFAULT_PASSES) == {"role", "group", "metadata"}

    def test_force_run_ceiling_is_5x_amber_max(self):
        """Sanity: $50 ceiling is wide enough above $10 amber max to be
        a meaningful safety net but not so wide it's useless."""
        assert FORCE_RUN_ABSOLUTE_CEILING_USD == 5 * AMBER_TIER_MAX_USD


# ──────────────────── estimate_curator_cost — pure function ──────────────────


class TestEstimateGoldenSetBooks:
    """The 4 golden-set books from Q-OPEN-6 must each land in the right tier
    so the gate works as designed.

    Numbers below are predicted using the algorithm in §NFR-1 — they're
    what the estimator MUST return. Actual Bedrock runs are validated
    separately via AC-9 integration tests."""

    def test_esccap_gl5_44pages_is_green(self):
        """44 pages × 3 passes ≈ $0.53 — well under $2 green threshold."""
        est = estimate_curator_cost(pages=44)
        assert est.tier == "green"
        assert est.estimate_usd < 1.00
        assert est.will_auto_run is True
        assert est.pages == 44
        assert len(est.passes) == 3

    def test_wsava_vacc_80pages_is_green(self):
        """80 pages × 3 passes ≈ $0.96 — still in green tier."""
        est = estimate_curator_cost(pages=80)
        assert est.tier == "green"
        assert est.estimate_usd < 1.50

    def test_bsava_haematology_700pages_is_amber(self):
        """700 pages × 3 passes ≈ $8.40 — amber tier (between $2 and $10)."""
        est = estimate_curator_cost(pages=700)
        assert est.tier == "amber"
        assert GREEN_TIER_MAX_USD < est.estimate_usd <= AMBER_TIER_MAX_USD
        # Auto-run continues with amber — only red blocks.
        assert est.will_auto_run is True

    def test_small_animal_im_1500pages_is_red(self):
        """1500 pages × 3 passes ≈ $18 — RED, hard skip, requires force-run.

        This is the canonical "save me from $$$ runaway" test. If this
        starts returning a non-red tier, the gate is broken."""
        est = estimate_curator_cost(pages=1500)
        assert est.tier == "red"
        assert est.estimate_usd > AMBER_TIER_MAX_USD
        assert est.will_auto_run is False


class TestPassesSubset:
    def test_single_pass_costs_one_third_of_three_pass(self):
        """Per-pass cost is symmetric across role/group/metadata."""
        full = estimate_curator_cost(pages=100)
        role_only = estimate_curator_cost(pages=100, passes=("role",))
        assert role_only.estimate_usd == pytest.approx(full.estimate_usd / 3)

    def test_breakdown_zero_for_omitted_passes(self):
        """When caller omits a pass, breakdown shows $0.00 for it — UI
        renders correctly without negative numbers or NaN."""
        role_only = estimate_curator_cost(pages=44, passes=("role",))
        assert role_only.breakdown.role_pass_usd > 0
        assert role_only.breakdown.group_pass_usd == 0.0
        assert role_only.breakdown.metadata_pass_usd == 0.0

    def test_passes_field_records_caller_selection(self):
        """Passes selection round-trips through the estimate so the UI
        can show "we'll only run X" if the caller chose a subset."""
        est = estimate_curator_cost(pages=44, passes=("role", "metadata"))
        assert est.passes == ("role", "metadata")


# ──────────────── Edge cases (zero pages, negative, huge) ────────────────────


class TestEdgeCases:
    def test_zero_pages_returns_zero_cost(self):
        est = estimate_curator_cost(pages=0)
        assert est.estimate_usd == 0.0
        assert est.tier == "green"
        assert est.will_auto_run is True
        assert est.estimated_input_tokens == 0
        assert est.estimated_output_tokens == 0

    def test_negative_pages_treated_as_zero(self):
        """Defensive: parse failures could pass through a negative or
        bogus page count. Estimator must not crash, must not over-
        estimate."""
        est = estimate_curator_cost(pages=-5)
        assert est.estimate_usd == 0.0
        assert est.tier == "green"

    def test_huge_book_caps_at_red_without_overflow(self):
        """10000 pages — way beyond any realistic vet book. Must classify
        as red, not crash on int overflow."""
        est = estimate_curator_cost(pages=10000)
        assert est.tier == "red"
        # ≈ $120 estimate — sanity check.
        assert est.estimate_usd > 100
        assert est.estimate_usd < 200


# ─────────────────────────── Output shape / serialization ────────────────────


class TestSerialization:
    def test_as_dict_returns_json_safe_primitives(self):
        """The endpoint serialises this dict. No dataclass / enum / float
        precision surprises."""
        est = estimate_curator_cost(pages=44)
        d = est.as_dict()
        assert isinstance(d["estimate_usd"], float)
        assert isinstance(d["tier"], str)
        assert isinstance(d["pages"], int)
        assert isinstance(d["passes"], list)
        assert isinstance(d["breakdown"], dict)
        assert isinstance(d["will_auto_run"], bool)
        # Rounding: 4 decimal places enough for $0.0001 precision but not
        # so many that floating-point garbage leaks (e.g. 0.176999999).
        assert len(str(d["estimate_usd"]).split(".")[-1]) <= 4

    def test_as_dict_tokens_match_per_page_constants(self):
        """Token counts surfaced to UI are a multiple of per-page constants."""
        est = estimate_curator_cost(pages=10)
        d = est.as_dict()
        n_passes = len(DEFAULT_PASSES)
        assert d["estimated_input_tokens"] == 10 * INPUT_TOKENS_PER_PAGE * n_passes
        assert d["estimated_output_tokens"] == 10 * OUTPUT_TOKENS_PER_PAGE * n_passes


# ──────────────────── Purity / no-side-effects guarantee ─────────────────────


class TestPurity:
    def test_estimator_idempotent(self):
        """Calling twice produces identical CostEstimate dataclasses."""
        a = estimate_curator_cost(pages=44)
        b = estimate_curator_cost(pages=44)
        assert a == b
        assert a.as_dict() == b.as_dict()

    def test_classify_tier_idempotent(self):
        """No hidden state."""
        for _ in range(3):
            assert classify_tier(5.0) == "amber"
            assert classify_tier(0.1) == "green"
            assert classify_tier(50.0) == "red"
