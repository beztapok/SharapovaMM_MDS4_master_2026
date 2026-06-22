"""FR-QA8 chunker dedup regression (2026-05-24).

Pre-fix: parsed.json with a body paragraph `* Ліпідонезалежні дріжджі…` on the
same page as a table cell `Вид*` produced TWO chunks in Chroma:
  • the table chunk (with footnote inline in cell after FR-QA8 unfold), AND
  • a separate body chunk `* Ліпідонезалежні дріжджі…` because the source
    text item still had role=body_text in parsed.json (classifier hadn't
    been re-run after the FR-QA8 structural extension landed).

The duplicate copy poisons RAG retrieval: top-K can return either chunk;
grounded_check sees two near-identical citations of the same definition;
the footnote text gets ~2× weight in vector ranking.

Fix: chunker calls collect_page_footnote_refs(…) over every page and adds
the matched self_refs to consumed_text_refs — same machinery that already
excludes caption-of-table refs. The skip is INDEPENDENT of content_role:
even if parsed.json still says role=body_text for the footnote source,
the chunker drops it.
"""

from __future__ import annotations

from vetdoc.application.chunk_document import _parsed_document_from_raw


def _parsed_raw_with_table_and_footnote(*, footnote_role: str) -> dict:
    """Synthetic parsed.json with:
      - one table on page 15 whose header cell has the marker `Вид*`,
      - one body paragraph `* Ліпідонезалежні...` on page 15 (role
        configurable so we can test both the post-classifier path and the
        legacy "parsed.json predates the classifier extension" path).
    """
    return {
        "schema_name": "DoclingDocument",
        "version": "1.0.0",
        "body": {
            "children": [
                {"$ref": "#/tables/0"},
                {"$ref": "#/texts/0"},
            ]
        },
        "texts": [
            {
                # The structural footnote source paragraph.
                "self_ref": "#/texts/0",
                "label": "text",
                "content_role": footnote_role,
                "text": "* Ліпідонезалежні дріжджі Malassezia ростуть на середовищах",
                "prov": [{
                    "page_no": 15,
                    "bbox": {"l": 50, "t": 200, "r": 500, "b": 180},
                }],
            },
        ],
        "tables": [
            {
                "self_ref": "#/tables/0",
                "label": "table",
                "captions": [],
                "prov": [{
                    "page_no": 15,
                    "bbox": {"l": 50, "t": 600, "r": 500, "b": 250},
                }],
                "data": {
                    "num_rows": 2,
                    "num_cols": 2,
                    "table_cells": [
                        {
                            "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                            "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                            "text": "Вид*",  # marker `*` lives in the table cell
                            "column_header": True,
                        },
                        {
                            "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                            "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                            "text": "Хазяїн", "column_header": True,
                        },
                        {
                            "start_row_offset_idx": 1, "end_row_offset_idx": 2,
                            "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                            "text": "Malassezia pachydermatis",
                        },
                        {
                            "start_row_offset_idx": 1, "end_row_offset_idx": 2,
                            "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                            "text": "Собаки",
                        },
                    ],
                },
            },
        ],
        "pictures": [],
        "pages": {"15": {"size": {"width": 612, "height": 792}}},
    }


class TestChunkerFootnoteDedup:
    def test_chunker_skips_footnote_paragraph_when_marker_in_table(self):
        """The body paragraph `* Ліпідонезалежні…` must NOT appear as a
        standalone chunk — its definition is already inlined into the
        table cell. This holds even when parsed.json still says
        role=body_text (legacy state)."""
        raw = _parsed_raw_with_table_and_footnote(footnote_role="body_text")
        parsed = _parsed_document_from_raw(raw)

        page15 = [p for p in parsed.pages if p.page_number == 15][0]

        # The table chunk should be present and contain the unfolded footnote.
        tables = [el for el in page15.elements if el.type == "table"]
        assert len(tables) == 1
        assert "(Ліпідонезалежні дріжджі Malassezia ростуть" in (tables[0].text or "")

        # The standalone body paragraph must NOT be in the page's elements.
        for el in page15.elements:
            if el.type == "paragraph":
                assert "Ліпідонезалежні дріжджі" not in (el.text or ""), (
                    f"footnote paragraph leaked as standalone chunk: {el.text!r}"
                )

    def test_chunker_skips_footnote_paragraph_when_role_already_footnote(self):
        """Same skip applies when parsed.json was produced AFTER the
        classifier extension and the source paragraph already carries
        role=footnote. Belt-and-suspenders: both signals consume the ref,
        so the chunk text appears exactly once in the output."""
        raw = _parsed_raw_with_table_and_footnote(footnote_role="footnote")
        parsed = _parsed_document_from_raw(raw)

        page15 = [p for p in parsed.pages if p.page_number == 15][0]

        paragraphs = [el for el in page15.elements if el.type == "paragraph"]
        # No standalone paragraph carrying the footnote text.
        for p in paragraphs:
            assert "Ліпідонезалежні" not in (p.text or "")

    def test_chunker_keeps_paragraph_when_marker_absent_from_tables(self):
        """No false positive: if no table cell on the page uses the `*`
        marker as an anchor, the paragraph stays a normal body chunk
        (it's not a footnote, just a stylistic asterisk). Body content
        loss would be worse than duplication."""
        raw = _parsed_raw_with_table_and_footnote(footnote_role="body_text")
        # Strip the marker out of every cell so structural signal misfires.
        for cell in raw["tables"][0]["data"]["table_cells"]:
            cell["text"] = cell["text"].replace("*", "")

        parsed = _parsed_document_from_raw(raw)
        page15 = [p for p in parsed.pages if p.page_number == 15][0]

        # The body paragraph SHOULD survive when no table cell anchors it.
        paragraphs = [el for el in page15.elements if el.type == "paragraph"]
        assert any(
            "Ліпідонезалежні" in (p.text or "") for p in paragraphs
        ), "body paragraph dropped despite no live footnote marker in any cell"
