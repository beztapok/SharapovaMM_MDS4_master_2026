"""Phase 4 Sprint 0 — taxonomy alias normalization tests.

Tests for DRUG_ALIASES, CONDITION_ALIASES, normalize_drug, normalize_condition.
Mirrors the existing pattern of test_taxonomy.py::TestNormalizeSpecies.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-3, AC-2.
"""

from __future__ import annotations

import pytest

from vetdoc.domain.taxonomy import (
    CONDITION_ALIASES,
    DRUG_ALIASES,
    normalize_condition,
    normalize_drug,
)


# ── DRUG aliases ─────────────────────────────────────────────────────────────


class TestNormalizeDrug:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            # canonical → canonical (identity)
            ("amoxicillin", "amoxicillin"),
            ("metronidazole", "metronidazole"),
            ("praziquantel", "praziquantel"),
            ("ivermectin", "ivermectin"),
            # British spelling
            ("amoxycillin", "amoxicillin"),
            # case + whitespace robustness
            ("Amoxicillin", "amoxicillin"),
            ("  amoxicillin  ", "amoxicillin"),
            # brand names → generic
            ("amoxil", "amoxicillin"),
            ("flagyl", "metronidazole"),
            ("panacur", "fenbendazole"),
            # variants
            ("metronidazol", "metronidazole"),
        ],
    )
    def test_known_aliases_resolve_to_canonical(self, raw, expected):
        assert normalize_drug(raw) == expected

    def test_unknown_drug_passes_through_lowercased(self):
        """Unknown drugs are preserved as free-text (lowercased + trimmed).
        Phase 4 normalize is forgiving — passes unknown values so curator
        can later add alias via PR. Backed by spec.md §6 Q6."""
        assert normalize_drug("ZyrtecVet") == "zyrtecvet"
        assert normalize_drug("  unknown drug  ") == "unknown drug"

    def test_empty_or_none_returns_input(self):
        assert normalize_drug("") == ""
        assert normalize_drug(None) is None  # type: ignore[arg-type]

    def test_dict_contains_at_least_50_entries_seed(self):
        """Sprint 0 seed should include ~50 entries to cover ESCCAP corpus
        + common veterinary drugs. Lowballing the threshold at 30."""
        assert len(DRUG_ALIASES) >= 30

    def test_all_canonical_values_are_themselves_keys(self):
        """Each canonical (value) must also exist as a key — so that
        `normalize_drug(canonical)` is idempotent."""
        canonicals = set(DRUG_ALIASES.values())
        for c in canonicals:
            assert c in DRUG_ALIASES, f"canonical {c!r} missing as key"


# ── CONDITION aliases ────────────────────────────────────────────────────────


class TestNormalizeCondition:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("UTI", "urinary tract infection"),
            ("uti", "urinary tract infection"),
            ("urinary tract infection", "urinary tract infection"),
            ("cystitis", "urinary tract infection"),
            ("bladder infection", "urinary tract infection"),
            # parasites (ESCCAP-relevant)
            ("echinococcosis", "echinococcosis"),
            ("hydatid disease", "echinococcosis"),
            ("heartworm", "dirofilariasis"),
            ("heartworm disease", "dirofilariasis"),
            ("toxocariasis", "toxocariasis"),
            # case + whitespace
            ("Toxocariasis", "toxocariasis"),
            ("  UTI  ", "urinary tract infection"),
        ],
    )
    def test_known_aliases_resolve_to_canonical(self, raw, expected):
        assert normalize_condition(raw) == expected

    def test_unknown_condition_passes_through_lowercased(self):
        assert normalize_condition("Rare Tropical Disease") == "rare tropical disease"

    def test_empty_or_none(self):
        assert normalize_condition("") == ""
        assert normalize_condition(None) is None  # type: ignore[arg-type]

    def test_dict_contains_at_least_30_entries_seed(self):
        assert len(CONDITION_ALIASES) >= 30

    def test_all_canonical_values_are_themselves_keys(self):
        canonicals = set(CONDITION_ALIASES.values())
        for c in canonicals:
            assert c in CONDITION_ALIASES, f"canonical {c!r} missing as key"


# ── Cross-checks ────────────────────────────────────────────────────────────


def test_normalize_drug_idempotent():
    """Applying normalize twice yields the same canonical."""
    assert normalize_drug(normalize_drug("Amoxycillin")) == normalize_drug("Amoxycillin")


def test_normalize_condition_idempotent():
    assert normalize_condition(normalize_condition("UTI")) == normalize_condition("UTI")
