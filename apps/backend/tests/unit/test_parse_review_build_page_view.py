"""Regression tests for `build_page_view` — the pure function that turns
walker output into the GET /pages/{n}/parsed response shape.

Original bug (2026-05-17): VLM-described pictures rendered as empty `text`
cells in the parse-review right pane and Raw Elements list. Root cause was
that the inline handler read `item.get("text")` for every kind, but
Docling pictures store the narrative under `vlm_description.text` and the
caption under `caption_text`. The handler had no `kind == "pictures"`
branch, so pictures fell through to the "text" path with empty content.

These tests pin the contract per-kind so the bug cannot regress silently.
"""

from __future__ import annotations

from vetdoc.api.parse_review import build_page_view


# ───────────────────── helpers ─────────────────────


def _picture(
    self_ref: str = "#/pictures/0",
    *,
    caption: str = "",
    vlm_text: str = "",
    structure: dict | None = None,
    bbox: dict | None = None,
    label: str = "picture",
    **extra,
) -> dict:
    item: dict = {
        "self_ref": self_ref,
        "label": label,
        "caption_text": caption,
        "captions": [],
        "prov": [{"page_no": 1, "bbox": bbox or {"l": 0, "t": 100, "r": 50, "b": 0}}],
    }
    if vlm_text or structure:
        item["vlm_description"] = {"text": vlm_text, "structure": structure}
    item.update(extra)
    return item


def _text(self_ref: str, text: str, label: str = "text", **extra) -> dict:
    item = {
        "self_ref": self_ref,
        "label": label,
        "text": text,
        "prov": [{"page_no": 1, "bbox": {"l": 0, "t": 100, "r": 50, "b": 0}}],
    }
    item.update(extra)
    return item


def _table(self_ref: str, data: dict | None = None) -> dict:
    return {
        "self_ref": self_ref,
        "label": "table",
        "data": data or {},
        "captions": [],
        "prov": [{"page_no": 1, "bbox": {"l": 0, "t": 100, "r": 50, "b": 0}}],
    }


# ───────────────────── picture path (the regression) ─────────────────────


def test_picture_with_vlm_text_renders_narrative():
    """The original bug: VLM-described picture must show its narrative."""
    seq = [(_picture(vlm_text="Step-by-step deworming protocol..."), "pictures")]
    elements, md = build_page_view(seq)
    assert len(elements) == 1
    assert "Step-by-step deworming protocol" in elements[0]["text"]
    assert "Step-by-step deworming protocol" in md


def test_picture_with_caption_only_renders_bold_caption():
    """No VLM yet, just a textbook caption → bold-formatted caption visible."""
    seq = [(_picture(caption="Figure 5.3.1: Amoxicillin pathway"), "pictures")]
    elements, _ = build_page_view(seq)
    assert elements[0]["text"] == "**Figure 5.3.1: Amoxicillin pathway**"


def test_picture_with_caption_plus_vlm_combines_both():
    seq = [(_picture(
        caption="Figure 1: Deworming flowchart",
        vlm_text="1. Lives indoors? 2. Has prey contact? ...",
    ), "pictures")]
    elements, _ = build_page_view(seq)
    text = elements[0]["text"]
    assert text.startswith("**Figure 1: Deworming flowchart**")
    assert "Lives indoors?" in text
    # Blank line between caption and narrative for readable rendering
    assert "**\n\n1." in text


def test_picture_with_structure_includes_kind_hint():
    """Structured masters get a `_(structured content: kind)_` hint so the
    curator knows to click the dedicated structured view on chunks-review."""
    seq = [(_picture(
        caption="",
        vlm_text="Numbered protocol text",
        structure={
            "kind": "decision_tree",
            "data": {"topic": "x", "root_node_id": 1, "nodes": [], "outcomes": []},
        },
    ), "pictures")]
    elements, _ = build_page_view(seq)
    text = elements[0]["text"]
    assert "Numbered protocol text" in text
    assert "_(structured content: decision_tree)_" in text


def test_picture_with_only_structure_still_renders_hint():
    """Edge: VLM returned empty narrative but valid structure → hint stays."""
    seq = [(_picture(
        caption="",
        vlm_text="",
        structure={"kind": "procedure", "data": {"topic": "x", "steps": []}},
    ), "pictures")]
    elements, _ = build_page_view(seq)
    assert elements[0]["text"] == "_(structured content: procedure)_"


def test_picture_with_nothing_renders_empty_text_no_crash():
    """Docling picture with no caption/no VLM — element still listed (so
    the curator can act on it) but text is empty. Must not crash."""
    seq = [(_picture(), "pictures")]
    elements, md = build_page_view(seq)
    assert elements[0]["text"] == ""
    assert md == ""  # nothing to render in the Markdown view


def test_picture_with_malformed_vlm_description_is_ignored():
    """If somehow vlm_description ends up as a string or list (corrupted
    parsed.json), the picture path must not raise — fall through to empty."""
    item = _picture(caption="OK caption")
    item["vlm_description"] = "garbage"  # not a dict
    seq = [(item, "pictures")]
    elements, _ = build_page_view(seq)
    # Caption still rendered; VLM content silently skipped.
    assert elements[0]["text"] == "**OK caption**"


# ───────────────────── existing kinds (regression guard) ─────────────────────


def test_table_renders_via_table_render_helper():
    """Tables go through render_table_to_markdown, not the text/picture path."""
    table = _table(
        "#/tables/0",
        data={
            "num_rows": 2, "num_cols": 2,
            "table_cells": [
                {"row_span": 1, "col_span": 1, "start_row_offset_idx": 0,
                 "end_row_offset_idx": 1, "start_col_offset_idx": 0,
                 "end_col_offset_idx": 1, "text": "Species", "column_header": True,
                 "row_header": False},
                {"row_span": 1, "col_span": 1, "start_row_offset_idx": 0,
                 "end_row_offset_idx": 1, "start_col_offset_idx": 1,
                 "end_col_offset_idx": 2, "text": "Dose", "column_header": True,
                 "row_header": False},
                {"row_span": 1, "col_span": 1, "start_row_offset_idx": 1,
                 "end_row_offset_idx": 2, "start_col_offset_idx": 0,
                 "end_col_offset_idx": 1, "text": "cat", "column_header": False,
                 "row_header": False},
                {"row_span": 1, "col_span": 1, "start_row_offset_idx": 1,
                 "end_row_offset_idx": 2, "start_col_offset_idx": 1,
                 "end_col_offset_idx": 2, "text": "10mg", "column_header": False,
                 "row_header": False},
            ],
        },
    )
    elements, _ = build_page_view([(table, "tables")])
    assert "Species" in elements[0]["text"]
    assert "10mg" in elements[0]["text"]


def test_empty_table_is_skipped_no_blank_row():
    """A table whose render returns empty string contributes no element."""
    elements, md = build_page_view([(_table("#/tables/0", data={}), "tables")])
    assert elements == []
    assert md == ""


def test_text_element_renders_as_paragraph():
    seq = [(_text("#/texts/0", "Body paragraph."), "texts")]
    elements, md = build_page_view(seq)
    assert elements[0]["text"] == "Body paragraph."
    assert md == "Body paragraph."


def test_section_header_renders_as_markdown_heading():
    seq = [(_text("#/texts/0", "5.3 Pharmacology",
                  label="section_header", level=2), "texts")]
    elements, md = build_page_view(seq)
    assert elements[0]["text"] == "5.3 Pharmacology"
    assert md == "## 5.3 Pharmacology"


def test_section_header_clamps_level_to_six():
    seq = [(_text("#/texts/0", "Deep heading",
                  label="section_header", level=42), "texts")]
    _, md = build_page_view(seq)
    assert md.startswith("######")  # h6 max


# ───────────────────── base_record propagation ─────────────────────


def test_base_record_carries_reviewer_overrides():
    """The reviewer_override + reviewer_include_in_chunks fields must reach
    the UI so the inclusion toggle UI shows the right state."""
    seq = [(_picture(
        vlm_text="x",
        reviewer_override=True,
        reviewer_include_in_chunks=False,
    ), "pictures")]
    elements, _ = build_page_view(seq)
    assert elements[0]["reviewer_override"] is True
    assert elements[0]["reviewer_include_in_chunks"] is False


def test_base_record_carries_content_role():
    """Content role + confidence + reason should be preserved for the
    META vs INFORMATIONAL badge on the right pane."""
    item = _picture(vlm_text="x")
    item["content_role"] = "body_text"
    item["content_role_confidence"] = 0.95
    item["content_role_reason"] = "default body"
    elements, _ = build_page_view([(item, "pictures")])
    assert elements[0]["content_role"] == "body_text"
    assert elements[0]["content_role_confidence"] == 0.95
    assert elements[0]["content_role_reason"] == "default body"


def test_element_index_is_sequential():
    """element_index must be 0,1,2,… so the UI can address each item via
    PATCH /elements/{index}/type|inclusion without ambiguity."""
    seq = [
        (_text("#/texts/0", "first"), "texts"),
        (_picture(vlm_text="second"), "pictures"),
        (_text("#/texts/1", "third"), "texts"),
    ]
    elements, _ = build_page_view(seq)
    assert [e["element_index"] for e in elements] == [0, 1, 2]


# ──────────────── Group-ref propagation (2026-05-24) ─────────────────────────
#
# Docling groups consecutive bullets under a `groups[N]` with label="list".
# build_page_view exposes that grouping to the frontend via a `group_ref`
# field on each element record. Walker recurses into the group's children,
# so the per-item view records come out flat — the group_ref tag is what
# lets the UI collapse them back into a single GroupCard with batch
# Include/Exclude and type override.


def test_list_item_carries_group_ref_when_in_list_group():
    seq = [
        ({"self_ref": "#/texts/100", "label": "list_item",
          "text": "First bullet", "prov": [{"page_no": 1}]}, "texts"),
        ({"self_ref": "#/texts/101", "label": "list_item",
          "text": "Second bullet", "prov": [{"page_no": 1}]}, "texts"),
    ]
    text_to_group = {
        "#/texts/100": "#/groups/5",
        "#/texts/101": "#/groups/5",
    }
    elements, _md = build_page_view(seq, text_to_list_group=text_to_group)
    assert len(elements) == 2
    assert elements[0]["group_ref"] == "#/groups/5"
    assert elements[1]["group_ref"] == "#/groups/5"


def test_isolated_text_has_no_group_ref():
    seq = [
        ({"self_ref": "#/texts/200", "label": "text",
          "text": "Plain paragraph", "prov": [{"page_no": 1}]}, "texts"),
    ]
    elements, _ = build_page_view(seq, text_to_list_group={})
    assert elements[0]["group_ref"] is None


def test_group_ref_field_present_even_without_mapping_kwarg():
    """Backward compat: callers that don't pass text_to_list_group still get
    the field (as None) so the frontend can rely on its presence."""
    seq = [
        ({"self_ref": "#/texts/1", "label": "text",
          "text": "Paragraph", "prov": [{"page_no": 1}]}, "texts"),
    ]
    elements, _ = build_page_view(seq)
    assert "group_ref" in elements[0]
    assert elements[0]["group_ref"] is None


def test_build_text_to_list_group_map_basic():
    """The map helper extracts (text_ref → group_ref) for every Docling group
    whose label is 'list'."""
    from vetdoc.api.parse_review import _build_text_to_list_group_map

    parsed = {
        "groups": [
            {"self_ref": "#/groups/0", "label": "list", "children": [
                {"$ref": "#/texts/10"},
                {"$ref": "#/texts/11"},
            ]},
            {"self_ref": "#/groups/1", "label": "list", "children": [
                {"$ref": "#/texts/12"},
            ]},
            # Non-list groups (e.g. inline) are ignored
            {"self_ref": "#/groups/2", "label": "inline", "children": [
                {"$ref": "#/texts/13"},
            ]},
        ],
    }
    m = _build_text_to_list_group_map(parsed)
    assert m == {
        "#/texts/10": "#/groups/0",
        "#/texts/11": "#/groups/0",
        "#/texts/12": "#/groups/1",
    }


def test_build_text_to_list_group_map_empty_doc():
    from vetdoc.api.parse_review import _build_text_to_list_group_map
    assert _build_text_to_list_group_map({}) == {}
    assert _build_text_to_list_group_map({"groups": []}) == {}
