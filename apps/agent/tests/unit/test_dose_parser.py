"""Phase 4 Sprint 2 — dose parser tests.

Regex-based numeric extraction from veterinary dose strings. Used by
``detect_conflicts.py`` to check if two DOSED_FOR_SPECIES edges across
sources prescribe overlapping or non-overlapping dose ranges.

Coverage scope (English patterns only — Cyrillic deferred to Phase 4.5):
  * Single dose:  "10 mg/kg"
  * Range:        "10-20 mg/kg"
  * Units:        mg, mcg, µg, g — all normalised to mg
  * Surrounding context: "10 mg/kg PO q12h × 7 days"
  * Whitespace:   "10 mg / kg", "10mg/kg", "10  mg/kg"
  * Decimals:     "0.5 mg/kg", "1.25-2.5 mg/kg"

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5 (DOSE conflict).
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §6.2.
"""

from __future__ import annotations

import pytest

from vetdoc_agent.core.dose_parser import (
    DoseRange,
    doses_overlap,
    parse_dose,
)


# ── parse_dose — single doses ───────────────────────────────────────────────


class TestParseSingleDose:
    def test_basic_mg_per_kg(self):
        result = parse_dose("10 mg/kg")
        assert result == DoseRange(10.0, 10.0)

    def test_mg_per_kg_no_space(self):
        result = parse_dose("10mg/kg")
        assert result == DoseRange(10.0, 10.0)

    def test_mg_per_kg_extra_spaces(self):
        result = parse_dose("10 mg / kg")
        assert result == DoseRange(10.0, 10.0)

    def test_decimal_dose(self):
        result = parse_dose("0.5 mg/kg")
        assert result == DoseRange(0.5, 0.5)

    def test_dose_with_surrounding_context(self):
        """Real-world strings have route + frequency tacked on."""
        result = parse_dose("10 mg/kg PO q12h × 7 days")
        assert result == DoseRange(10.0, 10.0)


# ── parse_dose — ranges ─────────────────────────────────────────────────────


class TestParseDoseRange:
    def test_simple_range(self):
        result = parse_dose("10-20 mg/kg")
        assert result == DoseRange(10.0, 20.0)

    def test_range_with_spaces(self):
        result = parse_dose("10 - 20 mg/kg")
        assert result == DoseRange(10.0, 20.0)

    def test_decimal_range(self):
        result = parse_dose("1.25-2.5 mg/kg")
        assert result == DoseRange(1.25, 2.5)

    def test_range_with_context(self):
        result = parse_dose("12-18 mg/kg orally every 24 hours")
        assert result == DoseRange(12.0, 18.0)


# ── parse_dose — units ──────────────────────────────────────────────────────


class TestUnits:
    def test_mcg_normalises_to_mg(self):
        # 500 mcg = 0.5 mg
        result = parse_dose("500 mcg/kg")
        assert result == DoseRange(0.5, 0.5)

    def test_micro_symbol_normalises_to_mg(self):
        result = parse_dose("500 µg/kg")
        assert result == DoseRange(0.5, 0.5)

    def test_grams_normalise_to_mg(self):
        # 0.01 g = 10 mg
        result = parse_dose("0.01 g/kg")
        assert result == DoseRange(10.0, 10.0)

    def test_case_insensitive_unit(self):
        result = parse_dose("10 MG/KG")
        assert result == DoseRange(10.0, 10.0)


# ── parse_dose — failure modes ──────────────────────────────────────────────


class TestParseFailure:
    def test_no_dose_returns_none(self):
        assert parse_dose("administer orally twice daily") is None

    def test_empty_string_returns_none(self):
        assert parse_dose("") is None

    def test_non_mg_per_kg_returns_none(self):
        """Total mg (not per-kg) is a different concept — out of scope.
        Spec keeps coverage limited to /kg dosing."""
        assert parse_dose("500 mg total") is None

    def test_unit_only_no_number_returns_none(self):
        assert parse_dose("mg/kg") is None


# ── doses_overlap ───────────────────────────────────────────────────────────


class TestDosesOverlap:
    def test_identical_ranges_overlap(self):
        a = DoseRange(10.0, 20.0)
        b = DoseRange(10.0, 20.0)
        assert doses_overlap(a, b) is True

    def test_disjoint_ranges_do_not_overlap(self):
        a = DoseRange(10.0, 20.0)
        b = DoseRange(30.0, 40.0)
        assert doses_overlap(a, b) is False

    def test_touching_ranges_overlap(self):
        """[10,20] vs [20,30] — touching at 20 should overlap (same value)."""
        a = DoseRange(10.0, 20.0)
        b = DoseRange(20.0, 30.0)
        assert doses_overlap(a, b) is True

    def test_one_contained_in_other_overlaps(self):
        a = DoseRange(5.0, 30.0)
        b = DoseRange(10.0, 20.0)
        assert doses_overlap(a, b) is True

    def test_partial_overlap(self):
        a = DoseRange(10.0, 20.0)
        b = DoseRange(15.0, 25.0)
        assert doses_overlap(a, b) is True

    def test_outside_tolerance_do_not_overlap(self):
        """[10,20] vs [25,30] — gap of 25% is well beyond 2×5% widening → conflict.
        (Tolerance is applied symmetrically — each range widens by tolerance_pct,
        so effective overlap window is ~2×tolerance_pct.)"""
        a = DoseRange(10.0, 20.0)
        b = DoseRange(25.0, 30.0)
        assert doses_overlap(a, b, tolerance_pct=5.0) is False

    def test_within_tolerance_overlap(self):
        """[10,20] vs [20.5,30] — 20.5 is <5% beyond 20 → tolerated."""
        a = DoseRange(10.0, 20.0)
        b = DoseRange(20.5, 30.0)
        assert doses_overlap(a, b, tolerance_pct=5.0) is True

    def test_single_point_doses_disjoint(self):
        """10 mg/kg vs 15 mg/kg — clear conflict, different protocols."""
        a = DoseRange(10.0, 10.0)
        b = DoseRange(15.0, 15.0)
        assert doses_overlap(a, b, tolerance_pct=5.0) is False
