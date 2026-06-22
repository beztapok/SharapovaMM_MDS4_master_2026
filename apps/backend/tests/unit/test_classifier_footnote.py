"""Regression test: Docling ``label="footnote"`` items are classified as the
META ``footnote`` role, so the standalone "* In specialised laboratories only"
line is dropped from chunks (it has already been folded inline into the cell
text by ``render_table_to_markdown``).

Without this guarantee, two failure modes appear in RAG:
  * the standalone fragment becomes its own chunk and pollutes retrieval, OR
  * the marker stays in the cell but its definition is split off into a
    sibling chunk, severing the marker↔definition link.
"""

from __future__ import annotations

from vetdoc.domain.content_role import ContentRole, is_informational
from vetdoc.infrastructure.parsers.content_classifier import classify_page_elements


def _footnote_elem(text: str) -> dict:
    return {
        "type": "paragraph",
        "label": "footnote",
        "text": text,
        "prov": [{"page_no": 36, "bbox": {"l": 0, "t": 0, "r": 0, "b": 0}}],
    }


class TestFootnoteLabelClassification:
    def test_marker_footnote_classified_as_footnote_role(self):
        classified, _ = classify_page_elements(
            [_footnote_elem("* In specialised laboratories only")],
            page_number=36, total_pages=40, document_language="en",
        )
        assert classified[0].content_role == ContentRole.FOOTNOTE.value
        assert classified[0].confidence == 1.0

    def test_glossary_footnote_classified_as_footnote_role(self):
        """No leading marker (``p.i. post infection``) — Docling labels it
        ``footnote`` anyway, and that's what wins. We don't try to re-parse
        the text shape at the classifier layer."""
        classified, _ = classify_page_elements(
            [_footnote_elem("p.i. post infection")],
            page_number=36, total_pages=40, document_language="en",
        )
        assert classified[0].content_role == ContentRole.FOOTNOTE.value

    def test_footnote_role_is_meta_not_informational(self):
        """The chunker filters via ``is_informational(role)``; FOOTNOTE must
        return False so the standalone item is excluded from chunks."""
        assert is_informational(ContentRole.FOOTNOTE.value) is False

    def test_footnote_label_beats_inline_pattern(self):
        """A footnote that happens to match an unrelated regex (e.g. one of
        the LEGAL or COVER_PAGE inline patterns) must still be classified as
        a footnote — Docling's explicit label is the strongest signal we have."""
        # Cover-page pattern would match "FOUR ALL CAPS WORDS HERE" — but the
        # ``label=footnote`` short-circuit fires first.
        elem = _footnote_elem("FOUR ALL CAPS WORDS HERE NOW")
        classified, _ = classify_page_elements(
            [elem],
            page_number=36, total_pages=40, document_language="en",
        )
        assert classified[0].content_role == ContentRole.FOOTNOTE.value

    def test_non_footnote_label_unaffected(self):
        """Sanity check — a plain body paragraph is still BODY_TEXT, not
        FOOTNOTE. The new branch only fires on the explicit Docling label."""
        elem = {
            "type": "paragraph",
            "label": "text",
            "text": "Echinococcus granulosus is a tapeworm.",
            "prov": [{"page_no": 1}],
        }
        classified, _ = classify_page_elements(
            [elem],
            page_number=1, total_pages=40, document_language="en",
        )
        assert classified[0].content_role == ContentRole.BODY_TEXT.value


class TestFootnoteStructuralSignal:
    """FR-QA8 extension (2026-05-24): when Docling outputs a footnote-shaped
    paragraph as label='text' AND the inline patterns don't catch it,
    promote to FOOTNOTE iff:
      * parse_footnote(text) returns a marker (e.g. `*` / `**` / `p.i.`), AND
      * that marker is present in some table_cells.text on the same page
        (the caller passes the page's marker set via page_table_markers=).
    """

    def test_marker_in_page_table_promotes_body_text_to_footnote(self):
        """The Ukrainian dermatology fixture page 15 case: footnote
        paragraphs were label='text' + role='body_text' because Docling
        didn't tag them and the inline patterns didn't match. The marker
        was live in a table cell (`Вид*`)."""
        elem = {
            "type": "paragraph",
            "label": "text",
            "text": "* Ліпідонезалежні дріжджі Malassezia ростуть на середовищах",
            "prov": [{"page_no": 15}],
        }
        classified, _ = classify_page_elements(
            [elem],
            page_number=15, total_pages=42, document_language="uk",
            page_table_markers={"*"},
        )
        assert classified[0].content_role == ContentRole.FOOTNOTE.value
        assert "structural footnote" in classified[0].reason

    def test_marker_not_in_page_table_no_promotion(self):
        """Same paragraph, but the page has NO table cell with `*` — must
        NOT be promoted. Defends against stylistic asterisks."""
        elem = {
            "type": "paragraph",
            "label": "text",
            "text": "* This is a styled note, not a footnote",
            "prov": [{"page_no": 5}],
        }
        classified, _ = classify_page_elements(
            [elem],
            page_number=5, total_pages=42, document_language="en",
            page_table_markers=set(),
        )
        # NOT FOOTNOTE — falls through to BODY_TEXT (or whatever the rest
        # of the cascade decides). The key guarantee: not promoted by us.
        assert classified[0].content_role != ContentRole.FOOTNOTE.value

    def test_double_asterisk_marker(self):
        """Marker `**` in a cell — paragraph `** definition` promoted."""
        elem = {
            "type": "paragraph",
            "label": "text",
            "text": "**   Деякі штами виявили ліпідо-залежні властивості",
            "prov": [{"page_no": 15}],
        }
        classified, _ = classify_page_elements(
            [elem],
            page_number=15, total_pages=42, document_language="uk",
            page_table_markers={"*", "**"},
        )
        assert classified[0].content_role == ContentRole.FOOTNOTE.value

    def test_no_page_table_markers_kwarg_backward_compat(self):
        """Old callers (no page_table_markers=) must keep prior behaviour.
        The `* foo bar` paragraph stays BODY_TEXT (since it's not label-tagged)."""
        elem = {
            "type": "paragraph",
            "label": "text",
            "text": "* Ліпідонезалежні дріжджі ростуть на середовищах",
            "prov": [{"page_no": 15}],
        }
        classified, _ = classify_page_elements(
            [elem],
            page_number=15, total_pages=42, document_language="uk",
        )
        assert classified[0].content_role != ContentRole.FOOTNOTE.value

    def test_list_item_with_digit_marker_promoted_to_footnote(self):
        """C1 fix (2026-05-24 review): the classifier used to require
        elem_type='paragraph' for the structural signal, which silently
        dropped list_item footnotes. Real case: ESCCAP TBE p.38 has
        `#/texts/674`:
            label='list_item', text='2 In dogs, there is no biphasic course...'
        — a footnote that Docling labeled as a list_item by mistake.
        With the fix, elem_type∈{paragraph, list} now both enter the
        structural-signal branch."""
        elem = {
            "type": "list",  # caller routes label='list_item' → etype='list'
            "label": "list_item",
            "text": "2 In dogs, there is no biphasic course as described in humans.",
            "prov": [{"page_no": 38}],
        }
        classified, _ = classify_page_elements(
            [elem],
            page_number=38, total_pages=80, document_language="en",
            page_table_markers={"1", "2"},  # both markers live in a Table 17 cell
        )
        assert classified[0].content_role == ContentRole.FOOTNOTE.value
        assert "structural footnote" in classified[0].reason
