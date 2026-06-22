"""Tests for TOC (table-of-contents) classification.

Two paths into role=TOC:

  • Sticky-section: a heading like "ТАБЛИЦІ" / "List of Figures" /
    "РИСУНКИ" sets the active META section to TOC; every following
    paragraph on the page inherits the role until an informational
    heading clears it.

  • Numbered-entry pattern: any standalone paragraph that looks like
    "Table 4: ..." / "Рисунок 11: ..." / "Tab. 2 — ..." is TOC even
    without a parent heading. Triggered by `_TOC_NUMBERED_ENTRY_PATTERN`.

  • Docling label: items marked `label="document_index"` are TOC by
    Docling's own classification — rendered shape doesn't matter.

These tests pin down each path so a future regex change has to keep them
all green.
"""

from vetdoc.infrastructure.parsers.content_classifier import classify_page_elements


def _elem(elem_type: str, text: str = "", label: str = "") -> dict:
    return {"type": elem_type, "text": text, "label": label or elem_type}


class TestTOCStickySection:
    def test_ukrainian_tablitsi_heading_makes_following_paragraphs_toc(self):
        elements = [
            _elem("heading", "ТАБЛИЦІ", "section_header"),
            _elem("paragraph", "Таблиця 1: Характеристика основних видів дерматофітів"),
            _elem("paragraph", "Таблиця 2: Дозування антифунгіцидних препаратів"),
        ]
        classified, _ = classify_page_elements(
            elements, page_number=4, total_pages=10, document_language="uk",
        )
        # The heading itself is TOC, and the following entries inherit.
        assert classified[0].content_role == "toc"
        assert classified[1].content_role == "toc"
        assert classified[2].content_role == "toc"

    def test_english_list_of_figures_heading_propagates(self):
        elements = [
            _elem("heading", "List of Figures", "section_header"),
            _elem("paragraph", "Figure 1: Round lesions on a dog"),
            _elem("paragraph", "Figure 2: Microscopic view of M. canis colonies"),
        ]
        classified, _ = classify_page_elements(
            elements, page_number=2, total_pages=10, document_language="en",
        )
        assert all(c.content_role == "toc" for c in classified)

    def test_informational_heading_breaks_toc_section(self):
        elements = [
            _elem("heading", "ТАБЛИЦІ", "section_header"),
            _elem("paragraph", "Таблиця 1: Дерматофіти"),
            _elem("heading", "ВСТУП", "section_header"),       # informational — break
            _elem("paragraph", "Дерматофітози — поширені захворювання шкіри."),
        ]
        classified, _ = classify_page_elements(
            elements, page_number=2, total_pages=10, document_language="uk",
        )
        assert classified[0].content_role == "toc"
        assert classified[1].content_role == "toc"
        assert classified[2].content_role == "body_text"
        assert classified[3].content_role == "body_text"


class TestBodyFigureCaptionsNotMisclassified:
    """Negative tests: a "Figure 2: Lesion on dog's nose" line in the BODY of
    a chapter (no preceding TOC heading) is a legitimate informational caption,
    not a TOC entry. The classifier must keep it as body_text — earlier
    revisions had an inline numbered-entry regex that false-positived these."""

    def test_body_figure_caption_kept_as_body(self):
        classified, _ = classify_page_elements(
            [_elem("paragraph", "Figure 2: Lesion on dog's nose, M. canis infection")],
            page_number=1, total_pages=1, document_language="en",
        )
        assert classified[0].content_role == "body_text"

    def test_body_rysunok_caption_kept_as_body(self):
        classified, _ = classify_page_elements(
            [_elem("paragraph", "Рисунок 7: Розвинена колонія Microsporum canis")],
            page_number=1, total_pages=1, document_language="uk",
        )
        assert classified[0].content_role == "body_text"

    def test_body_paragraph_starting_with_table_word_is_NOT_toc(self):
        classified, _ = classify_page_elements(
            [_elem("paragraph",
                   "Tables in this section list dosing for cats and dogs.")],
            page_number=1, total_pages=1, document_language="en",
        )
        assert classified[0].content_role == "body_text"


class TestDoclingDocumentIndexLabel:
    def test_table_with_document_index_label_classified_as_toc_not_table(self):
        # Docling marks list-of-figures tables specifically with
        # label="document_index". This must override the "tables are always
        # informational" rule.
        classified, _ = classify_page_elements(
            [_elem("table", text="| Figure 1: Lesion | 8 |", label="document_index")],
            page_number=1, total_pages=1, document_language="en",
        )
        assert classified[0].content_role == "toc"
