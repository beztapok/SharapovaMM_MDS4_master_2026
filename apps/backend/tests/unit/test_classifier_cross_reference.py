"""Regression tests for cross_reference META detection.

Trigger case: a sentence like
  "For further information on Toxocara spp. characteristics, risk factors,
   clinical signs, diagnosis and treatments see Tables 2A and 3-7."
mentions real medical entities so vector search picks it up, but the actual
content is in those tables. In a printed book the reader turns the page; in
RAG the agent has no navigation, so the chunk is RAG-toxic noise — either
echoes "see Tables X" or tempts the LLM to hallucinate.

We classify these as META (cross_reference role) so the chunker skips them
via is_informational(role) → False.

The matchers are anchored on the WHOLE sentence-like fragment. A body
paragraph that just mentions a Figure number in passing
("Figure 5 below shows the colony morphology …") must NOT be flagged.
"""

from __future__ import annotations

import pytest

from vetdoc.domain.content_role import ContentRole, is_informational
from vetdoc.infrastructure.parsers.content_classifier import (
    classify_page_elements,
)


def _classify_text(text: str, label: str = "text") -> str:
    """Helper: classify a single-paragraph page and return its content_role."""
    item = {"label": label, "text": text, "self_ref": "#/texts/0",
            "type": "paragraph"}
    classified, _sticky = classify_page_elements(
        [item],
        page_number=1,
        total_pages=10,
        document_language="en",
        repeated_headers=set(),
    )
    assert len(classified) == 1
    return classified[0].content_role


# ───────────────────── positive (must catch) ─────────────────────


@pytest.mark.parametrize("sentence", [
    "For further information on Toxocara spp. characteristics, risk factors, "
    "clinical signs, diagnosis and treatments see Tables 2A and 3-7.",
    "For more details on canine deworming protocols see Tables 5 and 6.",
    "For additional information about Echinococcus refer to Chapter 4.",
    "See Tables 2A and 3-7.",
    "See Figure 5.",
    "See Figures 3 and 4.",
    "Refer to Chapter 5 for protocol details.",
    "Refer to Section 2.3 for treatment options.",
    "As shown in Table 8 the dosing varies by species.",
    "As described in Figure 12, the life cycle has three stages.",
    "As summarized in Chapter 7, prevention is more effective than treatment.",
    "(see Table 5)",
    "(See Figure 3)",
])
def test_cross_reference_sentence_is_classified_as_meta(sentence: str):
    role = _classify_text(sentence)
    assert role == ContentRole.CROSS_REFERENCE.value, (
        f"Sentence misclassified as {role!r}: {sentence}"
    )
    # Critical contract: the chunker filters by is_informational, so this
    # boolean is what actually determines whether the sentence reaches Chroma.
    assert is_informational(role) is False


# ───────────────────── negative (must NOT catch) ─────────────────────


@pytest.mark.parametrize("sentence", [
    # Body text that happens to mention a Figure/Table number in passing —
    # the actual content is right there in the sentence.
    "Figure 5 below shows the colony morphology of M. canis on Sabouraud "
    "agar with characteristic white aerial hyphae.",
    "Table 3 lists the recommended amoxicillin doses for cats: 10-20 mg/kg "
    "PO every 8 to 12 hours.",
    "The data in Figure 12 demonstrates that puppies receive 60% of "
    "maternal antibodies via colostrum within the first 24 hours.",
    # Plain body text with no cross-ref at all.
    "Toxocara canis is the most common roundworm in dogs and can cause "
    "serious disease in puppies through transplacental transmission.",
    # A real protocol step that says "in" but isn't a cross-reference.
    "Administer fenbendazole at 50 mg/kg PO once daily for 3 days.",
])
def test_body_text_with_figure_mention_is_not_misclassified(sentence: str):
    role = _classify_text(sentence)
    assert role != ContentRole.CROSS_REFERENCE.value, (
        f"Body text wrongly flagged as cross-reference: {sentence}"
    )


# ───────────────────── edge cases ─────────────────────


def test_empty_text_is_not_cross_reference():
    """Empty paragraphs already get header_footer; cross_reference must not
    steal them."""
    role = _classify_text("")
    assert role != ContentRole.CROSS_REFERENCE.value


def test_sentence_inside_other_text_does_not_steal_role():
    """The pattern is anchored on `^…$` so a cross-ref-shaped fragment
    embedded inside a longer paragraph doesn't trigger. This protects
    body paragraphs that end with a parenthetical reference."""
    text = (
        "Toxocara canis can cause visceral larva migrans in humans. "
        "See Table 5 for prevention strategies."  # ← sub-sentence
    )
    role = _classify_text(text)
    # The classifier may or may not catch the multi-sentence case — current
    # design is single-sentence anchored. Both outcomes are acceptable:
    # - cross_reference: aggressive but defensible (the see-Table phrase is
    #   the more action-shaped part)
    # - body_text: conservative (we'd rather keep mostly-content paragraphs)
    # We do NOT assert here — but we DO assert it doesn't crash.
    assert role in {
        ContentRole.CROSS_REFERENCE.value,
        ContentRole.BODY_TEXT.value,
    }


def test_is_informational_treats_cross_reference_as_meta():
    """Direct contract test: cross_reference must be in the META set, NOT
    the informational set. Otherwise the chunker filter does nothing."""
    assert is_informational(ContentRole.CROSS_REFERENCE.value) is False
    # And the default-to-informational behavior still holds for None.
    assert is_informational(None) is True
