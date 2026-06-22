"""Tests for document_walker — orphan recovery + group expansion + caption injection."""

from vetdoc.infrastructure.parsers.document_walker import walk_pages


def _item(text: str, page: int, t: float, label: str = "text", self_ref: str = "") -> dict:
    """Build a minimal Docling-shape item for tests."""
    return {
        "text": text,
        "label": label,
        "self_ref": self_ref,
        "prov": [{"page_no": page, "bbox": {"t": t, "l": 0, "r": 0, "b": 0}}],
    }


class TestOrphanRecovery:
    def test_orphan_heading_inserted_above_body_by_bbox(self):
        # Body has one paragraph at t=400 on page 1. There's also an orphan
        # heading at t=700 (top of page) that's NOT in body.children.
        body_para = _item("Body paragraph", page=1, t=400, self_ref="#/texts/1")
        orphan_heading = _item("Section Title", page=1, t=700,
                                label="section_header", self_ref="#/texts/0")
        data = {
            "texts": [orphan_heading, body_para],
            "tables": [],
            "pictures": [],
            "groups": [],
            "body": {"children": [{"$ref": "#/texts/1"}]},  # body skips the heading
        }
        pages = walk_pages(data)
        assert 1 in pages
        seq = [(item["text"], kind) for item, kind in pages[1]]
        # Orphan heading must come BEFORE body paragraph because its bbox.t is higher.
        assert seq == [("Section Title", "texts"), ("Body paragraph", "texts")]

    def test_orphan_below_body_appended_after(self):
        body_para = _item("Body paragraph", page=1, t=600, self_ref="#/texts/0")
        orphan = _item("Footer note", page=1, t=100, self_ref="#/texts/1")
        data = {
            "texts": [body_para, orphan],
            "tables": [], "pictures": [], "groups": [],
            "body": {"children": [{"$ref": "#/texts/0"}]},
        }
        pages = walk_pages(data)
        seq = [item["text"] for item, _ in pages[1]]
        assert seq == ["Body paragraph", "Footer note"]

    def test_orphan_already_consumed_as_caption_is_not_recovered(self):
        # texts/0 is the caption of tables/0. It's not in body.children either,
        # but it MUST NOT be re-emitted by the orphan recovery.
        caption = _item("Table 1: Dosing", page=1, t=500,
                        label="caption", self_ref="#/texts/0")
        table = {
            "self_ref": "#/tables/0",
            "label": "table", "text": "",
            "prov": [{"page_no": 1, "bbox": {"t": 400, "l": 0, "r": 0, "b": 0}}],
            "captions": [{"$ref": "#/texts/0"}],
        }
        data = {
            "texts": [caption], "tables": [table], "pictures": [], "groups": [],
            "body": {"children": [{"$ref": "#/tables/0"}]},
        }
        pages = walk_pages(data)
        # Caption appears exactly once — injected before table by body walk,
        # NOT also re-emitted by orphan logic.
        kinds_texts = [(item.get("text") or item.get("label"), kind) for item, kind in pages[1]]
        captions = [t for t, k in kinds_texts if t == "Table 1: Dosing"]
        assert len(captions) == 1

    def test_texts_consumed_by_picture_children_are_not_recovered(self):
        """Regression: Docling layout analyzer sometimes wraps a table area
        in a "picture" container AND lists every cell text in the picture's
        `children` array. Without this exclusion, orphan recovery fishes
        all those cell fragments back into the page as paragraphs —
        duplicating the table content as a stream of single-word chunks.

        Seen on worm-control doc c8333f56 page 32: tables/9 had the proper
        cells, but pictures/29 also had 91 text children all of which my
        walker was recovering as orphans.
        """
        # Two text items are listed inside picture.children — they should
        # NOT surface as orphans.
        consumed_a = _item("Echinococcus", page=1, t=200,
                           label="text", self_ref="#/texts/100")
        consumed_b = _item("granulosus*", page=1, t=195,
                           label="text", self_ref="#/texts/101")
        # A normal body text item — should appear as orphan only if not in body.children.
        # Here we put it in body.children so it appears once.
        body_text = _item("Real paragraph", page=1, t=600,
                          label="text", self_ref="#/texts/200")
        picture = {
            "self_ref": "#/pictures/0",
            "label": "picture",
            "prov": [{"page_no": 1, "bbox": {"t": 300, "l": 0, "r": 0, "b": 100}}],
            "children": [
                {"$ref": "#/texts/100"},
                {"$ref": "#/texts/101"},
            ],
        }
        data = {
            "texts": [consumed_a, consumed_b, body_text],
            "tables": [], "pictures": [picture], "groups": [],
            "body": {"children": [
                {"$ref": "#/texts/200"},
                {"$ref": "#/pictures/0"},
            ]},
        }
        pages = walk_pages(data)
        page_texts = [(item.get("text"), kind) for item, kind in pages[1]]
        # The picture-consumed texts must NOT appear in the page sequence.
        assert ("Echinococcus", "texts") not in page_texts, page_texts
        assert ("granulosus*", "texts") not in page_texts, page_texts
        # The real body paragraph and the picture itself ARE in the output.
        assert any(t == "Real paragraph" for t, _ in page_texts)
        assert any(k == "pictures" for _, k in page_texts)


class TestGroupExpansion:
    def test_list_group_expanded_into_individual_items(self):
        items = [_item(f"Bullet {i}", page=1, t=500 - i * 10,
                        label="list_item", self_ref=f"#/texts/{i}")
                  for i in range(3)]
        group = {
            "self_ref": "#/groups/0", "label": "list",
            "children": [{"$ref": f"#/texts/{i}"} for i in range(3)],
        }
        data = {
            "texts": items, "tables": [], "pictures": [], "groups": [group],
            "body": {"children": [{"$ref": "#/groups/0"}]},
        }
        pages = walk_pages(data)
        seq = [item["text"] for item, _ in pages[1]]
        assert seq == ["Bullet 0", "Bullet 1", "Bullet 2"]


class TestCaptionInjection:
    def test_caption_emitted_before_table(self):
        caption = _item("Table 1: Dosing", page=1, t=550, label="caption",
                         self_ref="#/texts/0")
        table = {
            "self_ref": "#/tables/0", "label": "table", "text": "",
            "prov": [{"page_no": 1, "bbox": {"t": 500, "l": 0, "r": 0, "b": 0}}],
            "captions": [{"$ref": "#/texts/0"}],
        }
        data = {
            "texts": [caption], "tables": [table], "pictures": [], "groups": [],
            "body": {"children": [{"$ref": "#/tables/0"}]},
        }
        pages = walk_pages(data)
        seq = [(item.get("text") or "TABLE", kind) for item, kind in pages[1]]
        assert seq == [("Table 1: Dosing", "texts"), ("TABLE", "tables")]


class TestPagination:
    def test_items_grouped_by_prov_page_no(self):
        a = _item("A", page=1, t=500, self_ref="#/texts/0")
        b = _item("B", page=2, t=500, self_ref="#/texts/1")
        data = {
            "texts": [a, b], "tables": [], "pictures": [], "groups": [],
            "body": {"children": [{"$ref": "#/texts/0"}, {"$ref": "#/texts/1"}]},
        }
        pages = walk_pages(data)
        assert [item["text"] for item, _ in pages[1]] == ["A"]
        assert [item["text"] for item, _ in pages[2]] == ["B"]
