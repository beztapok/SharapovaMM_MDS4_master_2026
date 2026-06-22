"""Sprint 3: taxonomy-based hint extraction + missing-context detection.

The Sprint-1 placeholder `naive_extract_species` had 8 hand-typed tokens.
This module replaces it with a real lookup through Phase 1's
SPECIES_ALIASES (UA + RU + EN, ~60 surface forms).
"""

from __future__ import annotations

from vetdoc_agent.core.preprocess import (
    check_for_missing_context,
    extract_filter_hints,
)


# ── species extraction across languages ────────────────────────────────────


def test_species_ua():
    h = extract_filter_hints("Що дати кошеняті від глистів?")
    assert h.species == "cat"


def test_species_ru_inflected():
    """Cyrillic stems must match inflected forms (кошки/собаки/кролика)."""
    assert extract_filter_hints("Доза для кошки 4 кг?").species == "cat"
    assert extract_filter_hints("Дозировка для собаки?").species == "dog"
    assert extract_filter_hints("Что давать кролику?").species == "rabbit"


def test_species_en_strict_word_match():
    """English tokens must NOT match inside other words — `cat` inside
    `category` must miss (Phase 1 invariant)."""
    assert extract_filter_hints("What dose for a dog?").species == "dog"
    assert extract_filter_hints("Treatment category for parasites").species is None


def test_species_life_stage_normalization():
    """Phase 1 taxonomy collapses puppy/щенок/цуценя → dog (Invariant #2
    sub-rule). Sprint 3 preprocess inherits this behavior for free
    through SPECIES_ALIASES."""
    assert extract_filter_hints("Что давать щенку?").species == "dog"
    assert extract_filter_hints("Що давати цуценяті?").species == "dog"
    assert extract_filter_hints("What to give a puppy?").species == "dog"
    assert extract_filter_hints("Доза для котёнка?").species == "cat"


def test_species_multiword_alias():
    """guinea pig is a 2-word alias — must match as a phrase."""
    h = extract_filter_hints("Treatment for guinea pig")
    assert h.species == "guinea_pig"


def test_no_species_returns_none():
    h = extract_filter_hints("Как часто проводить дегельминтизацию?")
    assert h.species is None


def test_off_taxonomy_species_returns_none():
    """`шиншилла` is not in the closed taxonomy — return None, do NOT
    invent a value. Sprint 3 refusal_no_species needs the species hint
    to FAIL retrieval first, then refuses by name from `state.query`."""
    assert extract_filter_hints("Доза для шиншиллы?").species is None


# ── drug extraction ─────────────────────────────────────────────────────────


def test_drug_extracted_across_languages():
    assert "amoxicillin" in extract_filter_hints("Доза амоксициллина").drug_terms
    assert "amoxicillin" in extract_filter_hints("Доза амоксициліну").drug_terms
    assert "amoxicillin" in extract_filter_hints("amoxicillin dose").drug_terms


def test_multiple_drugs_extracted():
    h = extract_filter_hints("Сравнение празиквантела и эпсипрантела")
    assert "praziquantel" in h.drug_terms
    assert "epsiprantel" in h.drug_terms


def test_no_drug_returns_empty_list():
    assert extract_filter_hints("Что давать собаке?").drug_terms == []


# ── check_for_missing_context (UC2 clarify trigger) ────────────────────────


def test_dose_question_without_species_or_drug_triggers_clarify():
    """Classic UC2: 'Какую дозу давать?' — no species, no drug."""
    hints = extract_filter_hints("Какую дозу давать?")
    assert check_for_missing_context("Какую дозу давать?", hints) is True


def test_dose_question_with_species_does_not_trigger_clarify():
    """`Чем лечить кота?` has species → retrieve can scope by species,
    no need to clarify."""
    q = "Чем лечить кота?"
    hints = extract_filter_hints(q)
    assert check_for_missing_context(q, hints) is False


def test_dose_question_with_drug_does_not_trigger_clarify():
    """`Какая доза амоксициллина?` has drug — corpus may have species-
    independent dosing tables. Don't force clarify."""
    q = "Какая доза амоксициллина?"
    hints = extract_filter_hints(q)
    assert check_for_missing_context(q, hints) is False


def test_non_dose_question_does_not_trigger_clarify():
    """`Що таке Toxocara?` — concept query, not a dose query → no clarify."""
    q = "Що таке Toxocara canis?"
    hints = extract_filter_hints(q)
    assert check_for_missing_context(q, hints) is False


def test_empty_query_does_not_trigger_clarify():
    assert check_for_missing_context("", extract_filter_hints("")) is False


def test_ua_dose_markers_trigger_clarify():
    """UA wording must hit the trigger too — `дозування`, `як часто`."""
    q = "Яке дозування?"
    hints = extract_filter_hints(q)
    assert check_for_missing_context(q, hints) is True


def test_en_dose_markers_trigger_clarify():
    q = "What dose?"
    hints = extract_filter_hints(q)
    assert check_for_missing_context(q, hints) is True
