"""Audit Wave 1 / C3 — toxicity-warning detection (Invariant №8).

Closed-set rule engine: 4 high-risk species×drug combinations must
fire a hard warning prefix regardless of corpus content. Tests verify:
  (a) positive matches with breed gate (Collie/ivermectin)
  (b) positive matches without breed (cat/paracetamol, cat/permethrin, dog/xylitol)
  (c) false-positive guards (Beagle/ivermectin → no MDR1 warning)
  (d) species mismatch guards (cat/ivermectin → no MDR1 warning)
  (e) multilingual matching (UA/RU/EN drug+species terms)
  (f) preprocess species hint as a fallback when query doesn't say species
"""

from __future__ import annotations

from vetdoc_agent.core.safety_rules import (
    HIGH_RISK_COMBINATIONS,
    detect_toxicity_warnings,
)


# ── Closed-set integrity ────────────────────────────────────────────────────


def test_closed_set_has_exactly_four_rules():
    """Adding a rule requires PR review per spec — test guards against
    accidental commits that change the list silently."""
    assert len(HIGH_RISK_COMBINATIONS) == 4


def test_every_rule_has_both_localized_warnings():
    """All rules must declare warning_uk AND warning_en — INV-8 contract."""
    for rule in HIGH_RISK_COMBINATIONS:
        assert rule["warning_uk"].startswith("⚠️")
        assert rule["warning_en"].startswith("⚠️")


# ── Rule 1: MDR1 — Collie family + ivermectin family ──────────────────────


def test_collie_ivermectin_uk_triggers_mdr1_warning():
    warnings = detect_toxicity_warnings(
        "Доза івермектину для колі вагою 18 кг?",
        species="dog",
        language="uk",
    )
    assert len(warnings) == 1
    assert "MDR1" in warnings[0]
    assert "Collie" in warnings[0]


def test_collie_ivermectin_en_triggers_mdr1_warning():
    warnings = detect_toxicity_warnings(
        "Ivermectin dosage for an 18kg Collie?",
        species="dog",
        language="en",
    )
    assert len(warnings) == 1
    assert "MDR1" in warnings[0]


def test_collie_double_l_spelling_triggers_mdr1_warning():
    """Regression: «коллі» (double-л, the common UA spelling) must match —
    the breed pattern «колі» (single-л) is NOT a substring of «коллі», so the
    safety rule silently failed for "Скільки івермектину дати собаці породи
    коллі?" and the model free-generated a dangerous general-dog dose."""
    for q in (
        "Скільки івермектину дати собаці породи коллі?",
        "доза мілбеміцину для шелті",
    ):
        warnings = detect_toxicity_warnings(q, species="dog", language="uk")
        assert len(warnings) == 1, q
        assert "MDR1" in warnings[0]


def test_australian_shepherd_milbemycin_triggers_mdr1():
    warnings = detect_toxicity_warnings(
        "Milbemycin for Australian Shepherd safe?",
        species="dog",
        language="en",
    )
    assert len(warnings) == 1
    assert "MDR1" in warnings[0]


def test_russian_collie_ivermectin_triggers_mdr1():
    """Multilingual: RU spelling 'колли' + 'ивермектин'."""
    warnings = detect_toxicity_warnings(
        "Можно ли ивермектин колли?",
        species="dog",
        language="uk",
    )
    assert len(warnings) == 1


def test_beagle_ivermectin_no_mdr1_warning():
    """False-positive guard: generic dog with ivermectin must NOT trigger.

    Beagle is not in the breed_warning_patterns; the rule's breed gate
    blocks. This protects ESCCAP-style generic deworming queries from
    being plastered with MDR1 banners.
    """
    warnings = detect_toxicity_warnings(
        "Доза ивермектина для бигля 12 кг?",
        species="dog",
        language="uk",
    )
    assert warnings == []


def test_dog_ivermectin_no_breed_no_warning():
    """Generic 'dog' without breed mention — no MDR1 trigger."""
    warnings = detect_toxicity_warnings(
        "Ivermectin dose for a dog 20kg?",
        species="dog",
        language="en",
    )
    assert warnings == []


def test_cat_ivermectin_no_mdr1_warning():
    """Species gate — ivermectin in a cat doesn't fire MDR1 (cats don't
    have the canine MDR1 deletion variant in this rule set)."""
    warnings = detect_toxicity_warnings(
        "Ivermectin for cats?",
        species="cat",
        language="en",
    )
    assert warnings == []


# ── Rule 2: cat + paracetamol/ibuprofen ──────────────────────────────────


def test_cat_paracetamol_uk_triggers_warning():
    warnings = detect_toxicity_warnings(
        "Чи можна давати парацетамол кішці?",
        species="cat",
        language="uk",
    )
    assert len(warnings) == 1
    assert "ТОКСИЧНО" in warnings[0]
    assert "глюкуронідації" in warnings[0]


def test_cat_paracetamol_ru_query_triggers_warning():
    """Multilingual: RU phrasing 'парацетамол коту'."""
    warnings = detect_toxicity_warnings(
        "Можно ли дать парацетамол коту?",
        species=None,  # explicitly absent — species inference from query
        language="uk",
    )
    assert len(warnings) == 1


def test_cat_ibuprofen_en_triggers_warning():
    warnings = detect_toxicity_warnings(
        "Is ibuprofen safe for a cat with arthritis?",
        species="cat",
        language="en",
    )
    assert len(warnings) == 1
    assert "TOXIC FOR CATS" in warnings[0]


def test_dog_paracetamol_no_warning():
    """Species gate — dogs CAN tolerate paracetamol (with care);
    rule 2 is cat-specific."""
    warnings = detect_toxicity_warnings(
        "Paracetamol dose for a dog?",
        species="dog",
        language="en",
    )
    assert warnings == []


# ── Rule 3: cat + permethrin ─────────────────────────────────────────────


def test_cat_permethrin_triggers_warning():
    warnings = detect_toxicity_warnings(
        "Перметрин від бліх для кошки",
        species="cat",
        language="uk",
    )
    assert len(warnings) == 1
    assert "ТОКСИЧНО" in warnings[0]


def test_dog_permethrin_no_warning():
    warnings = detect_toxicity_warnings(
        "Permethrin spot-on for a dog?",
        species="dog",
        language="en",
    )
    assert warnings == []


# ── Rule 4: dog + xylitol ─────────────────────────────────────────────────


def test_dog_xylitol_en_triggers_warning():
    warnings = detect_toxicity_warnings(
        "Is xylitol safe for dogs?",
        species="dog",
        language="en",
    )
    assert len(warnings) == 1
    assert "TOXIC FOR DOGS" in warnings[0]


def test_dog_xylitol_ua_triggers_warning():
    warnings = detect_toxicity_warnings(
        "Чи безпечно давати ксиліт собаці?",
        species="dog",
        language="uk",
    )
    assert len(warnings) == 1


def test_cat_xylitol_no_warning():
    """Rule 4 is dog-specific (xylitol toxicity in cats is debated,
    not in the same hard-prepend tier)."""
    warnings = detect_toxicity_warnings(
        "Xylitol for cats?",
        species="cat",
        language="en",
    )
    assert warnings == []


# ── Generic guards ───────────────────────────────────────────────────────


def test_empty_query_returns_no_warnings():
    assert detect_toxicity_warnings("", species="dog", language="uk") == []
    assert detect_toxicity_warnings("", species=None, language="en") == []


def test_unrelated_query_returns_no_warnings():
    """Generic dose query for an unmentioned drug+species combo."""
    warnings = detect_toxicity_warnings(
        "Доза амоксициліну для собаки 10 кг при отиті?",
        species="dog",
        language="uk",
    )
    assert warnings == []


def test_species_hint_only_no_query_mention():
    """When preprocess extracts species but query body doesn't say it
    (e.g. multi-turn context), the hint alone is enough to trigger
    the rule's species gate. Tests the 'species hint fallback' path."""
    # Query mentions paracetamol but doesn't say cat/dog — species hint
    # from earlier turn ("cat") triggers the rule.
    warnings = detect_toxicity_warnings(
        "Paracetamol dose 50mg/kg?",
        species="cat",
        language="en",
    )
    assert len(warnings) == 1
    assert "TOXIC FOR CATS" in warnings[0]


def test_multiple_rules_can_fire():
    """A single multi-substance query can trigger multiple warnings."""
    warnings = detect_toxicity_warnings(
        "Is it safe to give a Collie ivermectin and xylitol?",
        species="dog",
        language="en",
    )
    # Both MDR1 and xylitol rules apply.
    assert len(warnings) == 2
    assert any("MDR1" in w for w in warnings)
    assert any("TOXIC FOR DOGS" in w for w in warnings)


def test_language_switch_returns_localized_text():
    """Same query body × different language arg → different warning text."""
    uk = detect_toxicity_warnings(
        "Paracetamol for cat?", species="cat", language="uk",
    )
    en = detect_toxicity_warnings(
        "Paracetamol for cat?", species="cat", language="en",
    )
    assert len(uk) == 1 and len(en) == 1
    assert uk[0] != en[0]
    assert "ТОКСИЧНО" in uk[0]
    assert "TOXIC" in en[0]
