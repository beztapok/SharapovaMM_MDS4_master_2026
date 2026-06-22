"""FR-QA12 regression (2026-05-24): consecutive list_items on a page
aggregate into a single markdown-list chunk.

Pre-fix: each bullet emit'd as a standalone chunk in Chroma. Real case from
ESCCAP dermatology fixture page 38 "2.3.1.e. Diagnosis" section: 1 intro
paragraph + 4 bullet points → 5 separate Chroma entries with no logical
binding. RAG retrieval needed luck in top-K to see all 4 diagnostic methods
together.

Post-fix: 4 consecutive list_items → 1 chunk:
    - In viral CNS infections with e.g. TBEV and WNV, mononuclear pleocytosis...
    - In LIV infection, there is an increase in serum antibody titres...
    - Immunohistochemistry, virus isolation and RT-PCR and serology...
    - Flaviviruses are usually eliminated by the immune system.

The paragraph above stays a separate paragraph chunk — section-level
aggregation (Variant B) is deferred backlog.
"""

from __future__ import annotations

from vetdoc.application.chunk_document import _parsed_document_from_raw


def _list_item(self_ref: str, text: str, page_no: int = 38) -> dict:
    """Docling-shape list_item text item with a bullet glyph prefix."""
    return {
        "self_ref": self_ref,
        "label": "list_item",
        "text": text,
        "prov": [{"page_no": page_no, "bbox": {"l": 0, "t": 0, "r": 0, "b": 0}}],
    }


def _paragraph(self_ref: str, text: str, page_no: int = 38) -> dict:
    return {
        "self_ref": self_ref,
        "label": "text",
        "text": text,
        "prov": [{"page_no": page_no, "bbox": {"l": 0, "t": 0, "r": 0, "b": 0}}],
    }


def _heading(self_ref: str, text: str, page_no: int = 38) -> dict:
    return {
        "self_ref": self_ref,
        "label": "section_header",
        "text": text,
        "level": 2,
        "prov": [{"page_no": page_no, "bbox": {"l": 0, "t": 0, "r": 0, "b": 0}}],
    }


def _raw_with_items(items: list[dict]) -> dict:
    """Wrap a flat item list as a parsed.json-shaped doc body."""
    refs = [{"$ref": item["self_ref"]} for item in items]
    by_kind: dict[str, list[dict]] = {"texts": [], "tables": [], "pictures": [], "groups": []}
    for item in items:
        # Crude routing — every fixture item here is a text item.
        by_kind["texts"].append(item)
    return {
        "schema_name": "DoclingDocument",
        "version": "1.0.0",
        "body": {"children": refs},
        "texts": by_kind["texts"],
        "tables": [],
        "pictures": [],
        "groups": [],
        "pages": {"38": {"size": {"width": 612, "height": 792}}},
    }


class TestBulletAggregation:
    def test_four_consecutive_list_items_become_one_chunk(self):
        """Real ESCCAP page 38 case."""
        raw = _raw_with_items([
            _paragraph("#/texts/0", "TBE is a seasonal disease which depends on…"),
            _list_item("#/texts/1", "\x84 In viral CNS infections with e.g. TBEV and WNV, mononuclear pleocytosis is found in the CSF of infected dogs."),
            _list_item("#/texts/2", "\x84 In LIV infection, there is an increase in serum antibody titres."),
            _list_item("#/texts/3", "\x84 Immunohistochemistry, virus isolation and RT-PCR and serology are used."),
            _list_item("#/texts/4", "\x84 Flaviviruses are usually eliminated by the immune system."),
        ])
        parsed = _parsed_document_from_raw(raw)
        page = [p for p in parsed.pages if p.page_number == 38][0]
        # Expectation: 1 paragraph chunk + 1 aggregated list chunk = 2 elements.
        assert len(page.elements) == 2, f"expected 2 elements, got {len(page.elements)}"
        assert page.elements[0].type == "paragraph"
        assert page.elements[1].type == "list"
        # The list chunk uses canonical `- ` markdown bullets.
        list_text = page.elements[1].text or ""
        assert list_text.count("\n- ") == 3, "expected 4 bullets separated by \\n- "
        assert list_text.startswith("- In viral CNS infections")
        # Font-glyph prefix '\x84' is gone.
        assert "\x84" not in list_text

    def test_paragraph_separator_flushes_buffer(self):
        """Inserting a paragraph between two groups of bullets must emit
        TWO list chunks, not one big merged one. Aggregation is "consecutive
        only" — a paragraph closes the bullet group."""
        raw = _raw_with_items([
            _list_item("#/texts/0", "• First group bullet 1"),
            _list_item("#/texts/1", "• First group bullet 2"),
            _paragraph("#/texts/2", "Some paragraph separating the two lists."),
            _list_item("#/texts/3", "• Second group bullet 1"),
            _list_item("#/texts/4", "• Second group bullet 2"),
        ])
        parsed = _parsed_document_from_raw(raw)
        page = [p for p in parsed.pages if p.page_number == 38][0]
        # 2 lists + 1 paragraph = 3 elements
        assert len(page.elements) == 3
        assert page.elements[0].type == "list"
        assert page.elements[1].type == "paragraph"
        assert page.elements[2].type == "list"
        # No cross-pollination of bullets between groups
        assert "Second group" not in page.elements[0].text
        assert "First group" not in page.elements[2].text

    def test_heading_separator_flushes_buffer(self):
        """A section_header in the middle also closes the bullet group."""
        raw = _raw_with_items([
            _list_item("#/texts/0", "▪ Bullet under heading 1"),
            _heading("#/texts/1", "Next section"),
            _list_item("#/texts/2", "▪ Bullet under heading 2"),
        ])
        parsed = _parsed_document_from_raw(raw)
        page = [p for p in parsed.pages if p.page_number == 38][0]
        # 1 list + 1 heading + 1 list = 3 elements
        list_chunks = [el for el in page.elements if el.type == "list"]
        assert len(list_chunks) == 2

    def test_isolated_list_item_still_emits_one_chunk(self):
        """A single bullet with no neighbours — still emitted as a one-item list."""
        raw = _raw_with_items([
            _list_item("#/texts/0", "‣ Only one bullet on this page"),
        ])
        parsed = _parsed_document_from_raw(raw)
        page = [p for p in parsed.pages if p.page_number == 38][0]
        assert len(page.elements) == 1
        assert page.elements[0].type == "list"
        assert page.elements[0].text.startswith("- Only one bullet")

    def test_bullet_glyph_normalization_removes_various_chars(self):
        """Different PDFs use different bullet glyphs. All get normalized."""
        raw = _raw_with_items([
            _list_item("#/texts/0", "\x84 \\x84 prefix"),
            _list_item("#/texts/1", "•   Unicode bullet"),
            _list_item("#/texts/2", "■    Black square"),
            _list_item("#/texts/3", "■ ■ Double black square — first glyph only stripped (and second too because non-alnum continues)"),
        ])
        parsed = _parsed_document_from_raw(raw)
        page = [p for p in parsed.pages if p.page_number == 38][0]
        list_text = page.elements[0].text
        # All four bullets normalized to `- `, no leading glyph chars left.
        for bullet_glyph in ("\x84", "•", "■"):
            assert bullet_glyph not in list_text

    def test_buffer_does_not_cross_pages(self):
        """A bullet at end of page 38 + bullet at start of page 39 must NOT
        merge — page boundary flushes the buffer."""
        items = [
            _list_item("#/texts/0", "• Page 38 last bullet", page_no=38),
            _list_item("#/texts/1", "• Page 39 first bullet", page_no=39),
        ]
        raw = _raw_with_items(items)
        # Add page 39 to pages map
        raw["pages"]["39"] = {"size": {"width": 612, "height": 792}}
        parsed = _parsed_document_from_raw(raw)
        page38 = [p for p in parsed.pages if p.page_number == 38][0]
        page39 = [p for p in parsed.pages if p.page_number == 39][0]
        assert len(page38.elements) == 1
        assert "Page 39" not in page38.elements[0].text
        assert len(page39.elements) == 1
        assert "Page 38" not in page39.elements[0].text
