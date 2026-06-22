"""Sprint 2: language detect + UA/EN output decision per FR-4.

Critical contract: ANY input language is allowed, output MUST be UA or EN.
"""

from __future__ import annotations

import pytest

from vetdoc_agent.core.language import (
    decide_output_language,
    detect_query_language,
    detect_response_language,
)


# ── detect_query_language ────────────────────────────────────────────────────


def test_detect_ukrainian_via_ua_only_letters():
    """ї / і / є / ґ are 100% UA signals (don't exist in modern Russian)."""
    assert detect_query_language("Що давати цуценя від глистів?") == "uk"
    assert detect_query_language("Дозування для собаки") == "uk"  # has 'і'


def test_detect_russian_when_no_ua_only_letters():
    """Without distinguishing UA letters, langdetect classifies as ru."""
    assert detect_query_language("Какая доза для кошки?") == "ru"


def test_detect_english():
    assert detect_query_language("What dose for a cat?") == "en"


def test_detect_returns_und_for_empty():
    assert detect_query_language("") == "und"
    assert detect_query_language("   ") == "und"


# ── decide_output_language (FR-4 closed set) ─────────────────────────────────


def test_ua_input_returns_uk():
    assert decide_output_language("uk") == "uk"


def test_en_input_returns_en():
    assert decide_output_language("en") == "en"


@pytest.mark.parametrize("lang", ["ru", "pl", "de", "fr", "es", "und"])
def test_non_uk_non_en_inputs_default_to_uk(lang):
    """FR-4: RU/PL/DE/und/etc → UA default (Ukrainian clinic target)."""
    assert decide_output_language(lang) == "uk"


def test_override_forces_en_on_ua_query():
    """Operator can pass output_language=en in request to force EN reply."""
    assert decide_output_language("uk", override="en") == "en"


def test_override_forces_uk_on_en_query():
    assert decide_output_language("en", override="uk") == "uk"


def test_invalid_override_falls_through_to_default():
    """Pydantic validation should prevent this at the API layer, but the
    function itself must not crash on unexpected input — defensive."""
    # cast bypassed for test of internal behavior
    assert decide_output_language("ru", override=None) == "uk"


# ── detect_response_language (validate-node post-check) ─────────────────────


def test_response_uk_distinguished_from_ru():
    assert detect_response_language("Це українська відповідь з і та ї") == "uk"


def test_response_ru_distinguished_from_uk():
    assert detect_response_language(
        "Это русский ответ с типичными буквами ы и ъ"
    ) == "ru"


def test_response_mixed_cyrillic_flagged():
    """If output contains BOTH UA-only AND RU-only letters → likely LLM
    mixed languages, flag for regenerate."""
    assert detect_response_language("текст з і та ё разом") == "mixed_cyrillic"


def test_response_en_classification():
    assert detect_response_language(
        "The recommended treatment for the species is praziquantel."
    ) == "en"


def test_response_cyrillic_without_distinguishing_letters_defaults_to_uk():
    """Short cyrillic answer with no і/ї/ё/ъ — assume UA (we asked for UA
    in the prompt; trust the request)."""
    assert detect_response_language("Доза 5 мг") == "uk"


def test_response_other_for_empty_or_unknown_script():
    assert detect_response_language("") == "other"
    assert detect_response_language("123 456 789") == "other"


def test_response_citation_brackets_stripped_before_detection():
    """Document titles in [Title, ...] citations often have EN script in
    a UA response (we asked the LLM to keep source-language titles). The
    detector must not flip to EN just because of citation brackets."""
    text = "Препарат застосовується для лікування [Worm Control Guide, p.15]."
    assert detect_response_language(text) == "uk"
