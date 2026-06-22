"""Tests for veterinary taxonomy normalization.

Plan invariant №2: species names entering chunk_metadata MUST be normalized
through this single source of truth, otherwise Phase 3 graph construction
gets duplicate nodes per language variant.
"""

import pytest

from vetdoc.domain.taxonomy import (
    DRUG_CATEGORIES,
    RELATION_TYPES,
    VALID_SPECIES,
    normalize_species,
)


class TestNormalizeSpecies:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            # Ukrainian
            ("кіт", "cat"),
            ("кішка", "cat"),
            ("кошеня", "cat"),
            ("собака", "dog"),
            ("цуценя", "dog"),
            ("кінь", "horse"),
            # Russian
            ("кот", "cat"),
            ("кошка", "cat"),
            # Life stages collapse to species (puppy, kitten, foal, etc).
            # The chunk_metadata.species field stores biological species, not age.
            # Age-specific dosing belongs in Dosage.notes.
            ("щенок", "dog"),     # RU "puppy" → dog species
            ("цуценя", "dog"),    # UA "puppy" → dog species
            ("kitten", "cat"),    # EN kitten  → cat species
            ("кошеня", "cat"),    # UA kitten  → cat species
            # English variants
            ("cat", "cat"),
            ("cats", "cat"),
            ("feline", "cat"),
            ("kitten", "cat"),
            ("dog", "dog"),
            ("canine", "dog"),
            ("puppy", "dog"),
            ("guinea pig", "guinea_pig"),
            ("guinea_pig", "guinea_pig"),
            ("bovine", "cattle"),
            ("swine", "pig"),
        ],
    )
    def test_known_species_normalize_to_canonical(self, raw: str, expected: str) -> None:
        assert normalize_species(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        ["xyz", "unknown_animal", "fdsa", "monkey", "elephant"],
    )
    def test_unknown_species_returns_none(self, raw: str) -> None:
        assert normalize_species(raw) is None

    def test_case_insensitive(self) -> None:
        assert normalize_species("CAT") == "cat"
        assert normalize_species("Кіт") == "cat"

    def test_strips_whitespace(self) -> None:
        assert normalize_species("  cat  ") == "cat"

    def test_empty_returns_none(self) -> None:
        assert normalize_species("") is None


class TestValidSpeciesList:
    def test_contains_core_species(self) -> None:
        for sp in ("cat", "dog", "horse", "rabbit", "cattle", "sheep", "goat", "pig"):
            assert sp in VALID_SPECIES

    def test_is_sorted_for_stable_diffs(self) -> None:
        assert VALID_SPECIES == sorted(VALID_SPECIES)

    def test_no_duplicates(self) -> None:
        assert len(VALID_SPECIES) == len(set(VALID_SPECIES))


class TestDrugCategories:
    def test_contains_required_categories(self) -> None:
        # The categories that must exist for veterinary RAG to be useful.
        for cat in ("antibiotic", "analgesic", "anesthetic", "vaccine", "other"):
            assert cat in DRUG_CATEGORIES


class TestRelationTypes:
    def test_contains_required_relation_types(self) -> None:
        # The relation types Phase 3 graph construction relies on.
        for rel in (
            "indicated_for",
            "contraindicated_for",
            "interacts_with",
            "dosed_for_species",
        ):
            assert rel in RELATION_TYPES
