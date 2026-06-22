"""Regression tests for 3 new META detection groups:
  - Section labels (APPENDIX / CHAPTER / SECTION / PART, plus Cyrillic)
  - Legal/Publishing (ISBN, copyright, edition info)
  - Cover-page (ALL-CAPS multi-word fragments)

Triggered by real corpus c8333f56 (worm-control ESCCAP doc) where Docling
mislabeled cover-page fragments and appendix titles as plain text, leaking
them into Chroma chunks. The critical negative test is "scientific binomials
in body text MUST NOT be misclassified as cover-page" — otherwise we'd
silently drop species names from the index.
"""

from __future__ import annotations

import pytest

from vetdoc.domain.content_role import ContentRole, is_informational
from vetdoc.infrastructure.parsers.content_classifier import (
    classify_page_elements,
)


def _classify(text: str, label: str = "text") -> str:
    item = {"label": label, "text": text, "self_ref": "#/texts/0",
            "type": "paragraph"}
    classified, _ = classify_page_elements(
        [item], page_number=1, total_pages=10,
        document_language="en", repeated_headers=set(),
    )
    return classified[0].content_role


# ───────────────────── section labels ─────────────────────


@pytest.mark.parametrize("text", [
    "APPENDIX 1",
    "APPENDIX 1 - GLOSSARY",
    "APPENDIX 2 - BACKGROUND",
    "APPENDIX I",  # Roman numeral
    "CHAPTER 5",
    "CHAPTER 5: Pharmacology",
    "CHAPTER 12 - Tapeworms",
    "SECTION 2.3",
    "SECTION 2.3.1",
    "SECTION 4 - Differential Diagnosis",
    "PART I",
    "PART 1 - Introduction",
    # Ukrainian
    "ДОДАТОК 1",
    "ДОДАТОК 2 - Глосарій",
    "РОЗДІЛ 5",
    # Russian
    "ПРИЛОЖЕНИЕ 1",
    "ГЛАВА 5",
])
def test_section_labels_classified_as_meta(text: str):
    role = _classify(text)
    assert role == ContentRole.HEADER_FOOTER.value, (
        f"Section label misclassified as {role!r}: {text!r}"
    )
    assert is_informational(role) is False


@pytest.mark.parametrize("text", [
    # "Chapter" used in prose, not as a label
    "This chapter focuses on parasitic worms in dogs.",
    "In this section we discuss the dosing of fenbendazole.",
    # Real body text mentioning chapter numbers
    "The protocol is described in detail in chapter 5 of the manual.",
])
def test_chapter_word_in_prose_is_not_section_label(text: str):
    """The regex requires the line to BEGIN with CHAPTER/SECTION/etc. — body
    sentences that mention these words mid-text must stay informational."""
    role = _classify(text)
    assert role != ContentRole.HEADER_FOOTER.value


# ───────────────────── legal/publishing ─────────────────────


@pytest.mark.parametrize("text", [
    "ISBN: 978-1-913757-18-2",
    "ISBN 978-1-913757-18-2",
    "ISBN: 0-13-110362-8",  # 10-digit form
    "© ESCCAP 2006-2021",
    "© 2024 Wiley & Sons",
    "(c) BSAVA 2020",
    "Copyright 2018 Veterinary Press",
    "First Edition Published by ESCCAP in December 2006",
    "Second Edition Published by Wiley in 2020",
    "Published by Elsevier",
    "Published in 2024",
    "All rights reserved",
    "See the Terms and Conditions on our website",
    "Creative Commons License",
])
def test_legal_publishing_classified_as_meta(text: str):
    """The chunker treats LEGAL and HEADER_FOOTER identically (both META) —
    some overlap is fine. Test the contract that matters: is_informational
    returns False, so the chunker skips."""
    role = _classify(text)
    assert role in {
        ContentRole.LEGAL.value,
        ContentRole.HEADER_FOOTER.value,
    }, f"Legal/publishing leaked into informational as {role!r}: {text!r}"
    assert is_informational(role) is False


@pytest.mark.parametrize("text", [
    # Real body text that mentions years but is content
    "Toxocara canis was first described by Werner in 1782.",
    "The 2024 BSAVA congress focused on parasitology.",
    # ISBN-like patterns in narrative
    "The drug ID number 12345-678 is the manufacturer reference.",
])
def test_year_or_id_in_prose_is_not_legal(text: str):
    """Body text mentioning years or ID-like numbers must not be flagged."""
    role = _classify(text)
    assert role != ContentRole.LEGAL.value


# ───────────────────── cover-page ─────────────────────


@pytest.mark.parametrize("text", [
    "EUROPEAN SCIENTIFIC COUNSEL",
    "COMPANION ANIMAL PARASITES",
    "WORLD VETERINARY ASSOCIATION",  # any 3 ALL CAPS words 4+ chars each
    "EUROPEAN SCIENTIFIC COUNSEL COMPANION ANIMAL",  # 5 words
])
def test_cover_page_multi_word_caps_classified(text: str):
    role = _classify(text)
    assert role == ContentRole.COVER_PAGE.value, (
        f"Cover-page candidate misclassified as {role!r}: {text!r}"
    )
    assert is_informational(role) is False


@pytest.mark.parametrize("text", [
    # CRITICAL: scientific binomials in body text — 2 words, must NOT match
    "Toxocara canis",
    "TOXOCARA CANIS",  # even ALL CAPS, only 2 words
    "ECHINOCOCCUS GRANULOSUS",
    "Dirofilaria immitis",
    "Ancylostoma caninum",
    # Single-word ALL CAPS (could be abbreviation, drug brand, etc.)
    "PARASITES",
    "SCIENTIFIC",
    "BSAVA",  # too short anyway
    "WSAVA",
    "AAHA",
    # Short abbreviations
    "FIV",
    "FeLV",  # mixed case, wouldn't match anyway
    "BUN",
    # Full sentences mid-paragraph
    "DOGS AND CATS share many parasites including roundworms.",
    "The CDC recommends annual screening for heartworm disease.",
    # Mixed case multi-word — not cover page material
    "Adult Worms in Dogs",
    "Worm Control",
    # Numbers/punctuation present — disqualifies
    "EUROPEAN SCIENTIFIC 2024",
    "EUROPEAN SCIENTIFIC, COUNSEL",
])
def test_cover_page_negatives_not_misclassified(text: str):
    """The pattern MUST NOT misclassify:
    - 2-word ALL CAPS (typical scientific binomial Genus species)
    - Single ALL CAPS words (abbreviations, drug names, species genus)
    - Mixed-case text (regular titles, body text)
    - Strings with digits or punctuation (real cover pages are pure CAPS).
    """
    role = _classify(text)
    assert role != ContentRole.COVER_PAGE.value, (
        f"Body text wrongly flagged as cover-page: {text!r}"
    )


# ───────────────────── precedence ─────────────────────


def test_meta_roles_take_precedence_over_default():
    """All three new groups override the default body_text assignment. The
    EXACT role can drift (LEGAL ↔ HEADER_FOOTER overlap in copyright space)
    — what matters is that it's META, not informational."""
    samples = [
        ("APPENDIX 1 - GLOSSARY", ContentRole.HEADER_FOOTER.value),
        ("ISBN: 978-1-913757-18-2", ContentRole.LEGAL.value),
        ("EUROPEAN SCIENTIFIC COUNSEL", ContentRole.COVER_PAGE.value),
    ]
    for text, expected in samples:
        actual = _classify(text)
        assert is_informational(actual) is False, (
            f"{text!r} expected META but got informational {actual!r}"
        )
        # The expected role is the design intent; deviation is OK as long
        # as it stays META. Document drift here for future audit.
        if actual != expected:
            print(f"NOTE: {text!r} routed to {actual} instead of {expected}")
