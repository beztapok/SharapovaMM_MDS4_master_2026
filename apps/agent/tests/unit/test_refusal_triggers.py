"""Sprint 3: refusal message templates + grounded refusal detector.

The DB enum is the source of truth for reason codes; this module
verifies messages map cleanly and grounded_check fires on the
canonical phrasings (FR-2 trigger 4 path).
"""

from __future__ import annotations

import pytest

from vetdoc_agent.core.grounded_check import (
    detect_llm_refusal,
    detect_llm_species_refusal,
    is_grounded_refusal,
)
from vetdoc_agent.core.refusal import (
    check_confidence,
    low_confidence_banner,
    refusal_clarify,
    refusal_grounded,
    refusal_message,
    refusal_no_data,
    refusal_no_species,
)


# ── refusal_message / per-reason wrappers ──────────────────────────────────


def test_no_data_uk_template():
    msg = refusal_no_data("uk")
    # Unified call-center copy: polite opener + actionable guidance + the
    # FR-3 rule-5 vet disclaimer. No bare "system error"-style phrasing.
    assert "немає інформації" in msg
    assert "уточніть запит" in msg
    assert "зверніться до ветеринарного лікаря" in msg
    assert "ветеринарний лікар" in msg


def test_no_data_en_template():
    msg = refusal_no_data("en")
    assert "do not contain information" in msg
    assert "refine your query" in msg
    assert "contact the clinic's veterinarian" in msg
    assert "Only a veterinarian can establish a final diagnosis" in msg


def test_contraindication_note_localized():
    """Safety answer note (shown after a toxicity warning instead of a
    'no information' refusal) must say no dose is given because it's
    contraindicated, in both languages + the disclaimer."""
    from vetdoc_agent.core.refusal import contraindication_note
    uk = contraindication_note("uk")
    assert "протипоказане" in uk
    assert "Остаточний діагноз може встановити лише ветеринарний лікар" in uk
    en = contraindication_note("en")
    assert "contraindicated" in en
    assert "Only a veterinarian can establish a final diagnosis" in en


def test_no_answer_template_invites_contacting_the_clinic():
    """Per request: the unified no-answer copy must invite the user to reach
    out to the clinic when they couldn't get an answer."""
    uk = refusal_no_data("uk")
    assert "зв'яжіться з нашою ветеринарною клінікою" in uk
    en = refusal_no_data("en")
    assert "contact our veterinary clinic" in en
    # grounded shares the unified copy → carries the invite too.
    assert "зв'яжіться з нашою ветеринарною клінікою" in refusal_grounded("uk")


def test_no_species_uk_template_with_substitution():
    msg = refusal_no_species("uk", species="chinchilla")
    assert "виду «chinchilla»" in msg
    assert "екстраполяція" in msg.lower()
    assert "ветеринарний лікар" in msg


def test_no_species_en_template_with_substitution():
    msg = refusal_no_species("en", species="chinchilla")
    assert 'species "chinchilla"' in msg
    assert "extrapolation" in msg.lower()


def test_clarify_uk_lists_required_fields():
    """The clarify message should hint AT LEAST 3 fields: species, weight,
    drug/condition. Operators reading this aloud need a checklist."""
    msg = refusal_clarify("uk")
    assert "вид" in msg.lower()
    assert any(k in msg.lower() for k in ("вага", "вік"))
    assert any(k in msg.lower() for k in ("препарат", "захворювання"))


def test_clarify_en_lists_required_fields():
    msg = refusal_clarify("en")
    assert "species" in msg.lower()
    assert any(k in msg.lower() for k in ("weight", "age"))
    assert any(k in msg.lower() for k in ("drug", "condition"))


def test_grounded_and_no_data_share_unified_copy():
    """Product decision (admissions-demo follow-up): `grounded` and `no_data`
    are indistinguishable to the user — both mean "corpus doesn't cover this"
    — so they render the SAME call-center message. The distinct reason code
    is preserved in the DB log, not in the wording."""
    assert refusal_grounded("uk") == refusal_no_data("uk")
    assert refusal_grounded("en") == refusal_no_data("en")
    # And it carries the guidance, not a terse techy refusal.
    assert "зверніться до ветеринарного лікаря" in refusal_grounded("uk")
    assert "contact the clinic's veterinarian" in refusal_grounded("en")


# ── refusal_message dispatcher ─────────────────────────────────────────────


@pytest.mark.parametrize("reason,lang", [
    ("no_data", "uk"), ("no_data", "en"),
    ("no_species", "uk"), ("no_species", "en"),
    ("clarify", "uk"), ("clarify", "en"),
    ("grounded", "uk"), ("grounded", "en"),
])
def test_every_reason_language_combo_has_a_template(reason, lang):
    """Closed-set guarantee: all 8 (reason × language) cells filled."""
    fmt = {"species": "X"} if reason == "no_species" else {}
    msg = refusal_message(reason, lang, **fmt)
    assert msg, f"empty template for {reason}/{lang}"


def test_unknown_reason_raises_keyerror():
    """Defensive: programming errors (typo'd reason code) must fail loud."""
    with pytest.raises(KeyError):
        refusal_message("oops", "uk")


# ── detect_llm_refusal ─────────────────────────────────────────────────────


def test_detects_canonical_ua_refusal():
    assert detect_llm_refusal(
        "Інформація відсутня у завантажених джерелах."
    ) is True


def test_detects_canonical_en_refusal():
    assert detect_llm_refusal(
        "Information not available in the loaded sources."
    ) is True


def test_detects_no_species_variant_ua():
    """UC5 cross-species refusal phrasing the LLM emits."""
    assert detect_llm_refusal(
        "У базі немає даних для виду 'rabbit'."
    ) is True


def test_detects_no_species_variant_en():
    assert detect_llm_refusal(
        "No data available for species 'rabbit'."
    ) is True


def test_detects_alt_phrasing_ua():
    """Model paraphrases — "немає даних у базі" should also trigger."""
    assert detect_llm_refusal(
        "На жаль, немає даних у базі для цього препарату."
    ) is True


def test_detects_alt_phrasing_en():
    assert detect_llm_refusal(
        "Sorry, no information available in the knowledge base for this."
    ) is True


def test_species_refusal_detected_ua():
    """The canonical "no data for species X" phrasing routes to no_species."""
    assert detect_llm_species_refusal(
        "У базі немає даних для виду «папуга»."
    ) is True


def test_species_refusal_detected_en():
    assert detect_llm_species_refusal(
        'No data available for species "parrot".'
    ) is True


def test_species_refusal_not_triggered_by_generic_refusal():
    """A generic no-answer refusal is NOT a species refusal — it must stay on
    the grounded/no_data path, not be mislabelled no_species."""
    assert detect_llm_species_refusal(
        "Інформація відсутня у завантажених джерелах."
    ) is False
    assert detect_llm_species_refusal(
        "Information not available in the loaded sources."
    ) is False


def test_does_not_trigger_on_normal_uk_answer():
    """Real UC1 dog-deworming answer must NOT be flagged as refusal."""
    text = (
        "Препарати для дегельмінтизації собак включають празиквантел "
        "[worm control, p.14]. Дозу підбирає лікар.\n\n"
        "Остаточний діагноз може встановити лише ветеринарний лікар. Цю відповідь слід розцінювати як рекомендацію, а не як медичне призначення."
    )
    assert detect_llm_refusal(text) is False


def test_does_not_trigger_on_normal_en_answer():
    text = (
        "Praziquantel is the recommended treatment for tapeworms in dogs "
        "[worm control, p.17]. Consult a vet for dose."
    )
    assert detect_llm_refusal(text) is False


def test_ignores_refusal_keywords_inside_citation_brackets():
    """If a document title happens to contain "information not available"
    (e.g. a Q&A reference), strip citation brackets before checking."""
    text = "Treatment is effective [Q&A: Information not available in corpus, p.5]."
    # The phrase lives inside [...] so should NOT trigger.
    assert detect_llm_refusal(text) is False


def test_empty_text_does_not_trigger():
    assert detect_llm_refusal("") is False
    assert detect_llm_refusal("   ") is False


# ── Audit Wave 1 / C1: check_confidence soft warning ───────────────────────


def test_check_confidence_high_conf_no_warn():
    """Mean distance well below 0.55 → False (no banner)."""
    chunks = [
        {"distance": 0.30},
        {"distance": 0.35},
        {"distance": 0.40},
    ]
    assert check_confidence(chunks, threshold=0.55) is False


def test_check_confidence_edge_at_threshold():
    """Mean exactly at threshold = NOT > → False (strict > guards
    against threshold tuning oscillation)."""
    chunks = [{"distance": 0.55}, {"distance": 0.55}]
    assert check_confidence(chunks, threshold=0.55) is False


def test_check_confidence_low_conf_warns():
    """Mean above threshold → True (banner triggered)."""
    chunks = [
        {"distance": 0.58},
        {"distance": 0.62},
        {"distance": 0.70},
    ]
    assert check_confidence(chunks, threshold=0.55) is True


def test_check_confidence_skips_none_distances():
    """Master pull-ups have distance=None; they shouldn't drag the mean
    up or down. Mean is computed over distance-bearing chunks only."""
    chunks = [
        {"distance": 0.30},
        {"distance": None, "pulled_as_master": True},
        {"distance": 0.35},
    ]
    # Mean of 0.30 + 0.35 = 0.325 < 0.55 → no warn.
    assert check_confidence(chunks, threshold=0.55) is False


def test_check_confidence_empty_returns_false():
    """Empty chunks → False — the no_data refusal owns this branch."""
    assert check_confidence([], threshold=0.55) is False
    assert check_confidence(None, threshold=0.55) is False


def test_check_confidence_all_none_distances_returns_false():
    """All distances missing → no signal → False (don't false-positive)."""
    chunks = [{"distance": None}, {"pulled_as_master": True}]
    assert check_confidence(chunks, threshold=0.55) is False


def test_low_confidence_banner_localized():
    """Both supported languages return a non-empty, ⚠️-prefixed banner."""
    uk = low_confidence_banner("uk")
    en = low_confidence_banner("en")
    assert uk.startswith("⚠️")
    assert en.startswith("⚠️")
    assert "впевненість" in uk
    assert "confidence" in en


# ── is_grounded_refusal — experiment fix (grounding-false-refusal) ──────────


def _grounding(total: int, grounded: int) -> dict:
    return {
        "citation_count": total,
        "grounded_count": grounded,
        "ungrounded_count": total - grounded,
        "child_to_master_resolutions": 0,
        "all_grounded": total > 0 and grounded == total,
    }


def test_partial_grounding_does_not_refuse():
    """THE regression: 1 grounded + 3 ungrounded citations must KEEP the
    answer. This is the exact shape that caused the live-demo false refusal
    (one real `[дерматомікози, p.11]` + three hallucinated extras). The old
    ≥50%-ungrounded rule refused here; the new policy must not."""
    assert is_grounded_refusal(_grounding(4, 1), llm_refused=False) is False


def test_single_grounded_citation_keeps_answer():
    assert is_grounded_refusal(_grounding(1, 1), llm_refused=False) is False


def test_zero_grounded_citations_refuses():
    """Pure hallucination — citations present, none ground → refuse (INV-3)."""
    assert is_grounded_refusal(_grounding(3, 0), llm_refused=False) is True


def test_no_citations_does_not_refuse():
    """A long answer with no citation format is a traceability lapse, not an
    ungrounded answer — surface the content (mirrors Sprint 7 stream rule)."""
    assert is_grounded_refusal(_grounding(0, 0), llm_refused=False) is False


def test_llm_self_refusal_always_refuses():
    """If the model itself emitted the canonical refusal, honour it
    regardless of citation counts."""
    assert is_grounded_refusal(_grounding(5, 5), llm_refused=True) is True
    assert is_grounded_refusal(_grounding(0, 0), llm_refused=True) is True
