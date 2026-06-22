"""Regression test for classifier check #1: tables with empty `text` (Docling
TableItem.text is always empty — content lives in data.table_cells) MUST NOT
be classified as header_footer "empty".
"""

from vetdoc.infrastructure.parsers.content_classifier import classify_page_elements


def _elem(elem_type: str, text: str = "", label: str = "") -> dict:
    return {"type": elem_type, "text": text, "label": label or elem_type}


class TestTableEmptyTextBypass:
    def test_table_with_empty_text_is_NOT_classified_as_empty_header_footer(self):
        # A Docling TableItem always has text="" because the actual content
        # lives in data.table_cells. The classifier must look at elem_type and
        # NOT short-circuit through the "empty" branch.
        # (Specific table label `document_index` lands in TOC by design — see
        # test_classifier_toc.py; the assertion here only guards "not empty".)
        classified, _ = classify_page_elements(
            [_elem("table", text="", label="data_table")],
            page_number=1, total_pages=1, document_language="en",
        )
        assert len(classified) == 1
        assert classified[0].content_role == "table"

    def test_image_caption_with_empty_text_skipped_gracefully(self):
        # image_caption with no text is allowed through the empty check;
        # downstream code (chunker) decides whether to keep it. The point of
        # this test is that the classifier doesn't FALSELY mark it header_footer.
        classified, _ = classify_page_elements(
            [_elem("image_caption", text="", label="picture")],
            page_number=1, total_pages=1, document_language="en",
        )
        assert classified[0].content_role != "header_footer"

    def test_non_table_empty_text_still_filtered_as_header_footer(self):
        # The bypass only applies to tables/image_captions. A bare empty
        # paragraph element should still be filtered out.
        classified, _ = classify_page_elements(
            [_elem("paragraph", text="", label="text")],
            page_number=1, total_pages=1, document_language="en",
        )
        assert classified[0].content_role == "header_footer"
        assert classified[0].reason == "empty"
