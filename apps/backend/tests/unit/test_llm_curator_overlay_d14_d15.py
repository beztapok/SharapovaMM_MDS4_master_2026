"""Phase 5 Sprint 4.6 — regression tests for AC-12 (D-14) + AC-13 (D-15).

These reproduce two production failures on ESCCAP GL3:

* **D-14 / AC-12**: merge_hint combining caption + table loses the
  table body. Docling ``TableItem.text`` is always empty (content
  lives in ``data.table_cells``); overlay's ``i.get("text")`` returns
  empty → concatenation drops the whole table. ESCCAP GL3 page 5 lost
  Table 1 body (parasitic arthropod taxonomy).

* **D-15 / AC-13**: when a merge_hint and a group_hint reference
  overlapping members (e.g. merge ``[188, 189]`` + group
  ``[189, 190, 191, 192, 193]``), sequential application creates a
  chain of ``reviewer_replaced_by`` links the walker can't resolve →
  silent loss. ESCCAP GL3 page 15 lost the entire "Treatment" section
  including the safety-critical pyrethroid-toxicity warning for cats.

Both tests fail before Sprint 4.6 fixes and pass after.
"""

from __future__ import annotations

import pytest

from vetdoc.application.llm_curator_overlay import (
    LLMOverlay,
    _MergeHint,
    apply_llm_overlays_inplace,
)


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def _raw_with_caption_and_table() -> dict:
    """Minimal ``parsed.raw_json`` shape for a caption + table on a page.

    Mirrors how Docling stores tables: ``TableItem.text`` is empty,
    content lives in ``data.table_cells``. The text caption (#/texts/0)
    is referenced from ``pictures[0].captions[]`` in the typical case,
    but here we keep it simpler — only the merge_hint binds them.
    """
    return {
        "texts": [
            {
                "self_ref": "#/texts/0",
                "label": "caption",
                "text": "Table 1: External parasites of dogs and cats",
                "content_role": "caption",
                "prov": [{"page_no": 5}],
            },
        ],
        "tables": [
            {
                "self_ref": "#/tables/0",
                "label": "table",
                # Docling always leaves text empty on TableItem.
                "text": "",
                "content_role": "table",
                "prov": [{"page_no": 5}],
                "data": {
                    "num_rows": 2,
                    "num_cols": 2,
                    "table_cells": [
                        {
                            "start_row_offset_idx": 0,
                            "end_row_offset_idx": 1,
                            "start_col_offset_idx": 0,
                            "end_col_offset_idx": 1,
                            "text": "Class",
                            "column_header": True,
                        },
                        {
                            "start_row_offset_idx": 0,
                            "end_row_offset_idx": 1,
                            "start_col_offset_idx": 1,
                            "end_col_offset_idx": 2,
                            "text": "Examples",
                            "column_header": True,
                        },
                        {
                            "start_row_offset_idx": 1,
                            "end_row_offset_idx": 2,
                            "start_col_offset_idx": 0,
                            "end_col_offset_idx": 1,
                            "text": "Acari",
                            "column_header": False,
                        },
                        {
                            "start_row_offset_idx": 1,
                            "end_row_offset_idx": 2,
                            "start_col_offset_idx": 1,
                            "end_col_offset_idx": 2,
                            "text": "ticks and mites",
                            "column_header": False,
                        },
                    ],
                },
            },
        ],
        "pictures": [],
        "groups": [],
        "pages": {"5": {}},
    }


def _raw_with_section_and_paragraphs() -> dict:
    """Minimal raw_json mirroring ESCCAP GL3 page 15 structure:

    - #/texts/0 — section heading "2.4 Treatment of an existing infestation"
    - #/texts/1..5 — 5 body paragraphs (the treatment protocol)
    - #/texts/6 — pyrethroid safety warning
    """
    paragraphs = [
        "Ticks should be removed as soon as possible after attachment to "
        "minimize disease transmission.",
        "Use fine-tipped tweezers or a tick removal hook. Avoid oil, alcohol, "
        "or ether — these methods cause regurgitation and increase pathogen "
        "transmission risk.",
        "Dispose of removed ticks safely. Apply acaricide to any undetected "
        "life stages on the animal.",
        "Assess pathogen transmission risk after infestation, especially "
        "in endemic regions.",
        "Institute tick prophylaxis after diagnosis.",
    ]
    safety_warning = (
        "WARNING: synthetic pyrethroids are highly toxic to cats. Never apply "
        "dog-formulated pyrethroid products to cats; manage households with "
        "both species accordingly."
    )

    return {
        "texts": [
            {
                "self_ref": "#/texts/0",
                "label": "section_header",
                "text": "2.4 Treatment of an existing infestation",
                "content_role": "section_header",
                "prov": [{"page_no": 15}],
            },
            *[
                {
                    "self_ref": f"#/texts/{i + 1}",
                    "label": "text",
                    "text": para,
                    "content_role": "body_text",
                    "prov": [{"page_no": 15}],
                }
                for i, para in enumerate(paragraphs)
            ],
            {
                "self_ref": "#/texts/6",
                "label": "text",
                "text": safety_warning,
                "content_role": "body_text",
                "prov": [{"page_no": 15}],
            },
        ],
        "tables": [],
        "pictures": [],
        "groups": [],
        "pages": {"15": {}},
    }


# ---------------------------------------------------------------------------
# D-14 / AC-12 — merge preserves table body
# ---------------------------------------------------------------------------


def test_d14_caption_plus_table_skipped_by_d17():
    """Sprint 4.6.1 D-17 supersedes D-14 at the overlay layer: any
    hint that references a table or picture is now skipped — the
    chunker's native ``tables`` branch handles caption + footnote
    inlining better than overlay's text concat (which the LangChain
    splitter then chops into "Table 1: Overview" 41-char head
    fragments). D-14's ``_render_member_text`` helper is kept as
    defensive code for hypothetical text-only merges that still want
    to render a table member, but the production code path no longer
    reaches it on caption+table inputs.
    """
    raw = _raw_with_caption_and_table()
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(
                page_no=5,
                member_refs=["#/texts/0", "#/tables/0"],
                kind="merge",
                rationale="Caption + table inseparable",
            )
        ],
    )

    counts = apply_llm_overlays_inplace(raw, overlay)
    # D-17: hint skipped because of table member.
    assert counts.get("hints_skipped_table_or_picture", 0) == 1
    assert counts["merges_applied"] == 0
    # Caption text unmutated, table not marked replaced — chunker
    # will yield the table natively with caption from `captions[]`.
    assert raw["texts"][0]["text"] == "Table 1: External parasites of dogs and cats"
    assert "reviewer_replaced_by" not in raw["tables"][0]


def test_d14_render_member_text_helper_handles_tables():
    """The ``_render_member_text`` helper from D-14 fix correctly
    materialises a Docling table's data via ``render_table_to_markdown``.
    Kept as defensive code for any future hint shape that bypasses
    D-17 (none currently — but the helper is the right tool if such
    a hint ever needs to apply)."""
    from vetdoc.application.llm_curator_overlay import _render_member_text
    table = {
        "self_ref": "#/tables/0",
        "data": {
            "num_rows": 2, "num_cols": 1,
            "table_cells": [
                {"start_row_offset_idx": 0, "end_row_offset_idx": 1,
                 "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                 "text": "Sub-class", "column_header": True},
                {"start_row_offset_idx": 1, "end_row_offset_idx": 2,
                 "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                 "text": "Insecta", "column_header": False},
            ],
        },
        "text": "",  # Docling tables always have empty text
    }
    rendered = _render_member_text(table)
    assert "Sub-class" in rendered
    assert "Insecta" in rendered
    assert "|" in rendered  # markdown table format


# ---------------------------------------------------------------------------
# D-15 / AC-13 — overlapping merge + group hints
# ---------------------------------------------------------------------------


def test_d15_drop_merge_when_overlaps_group_member():
    """Page-15 reproduction. LLM emits:
       merge_hint [text/0 heading, text/1 first body para]
       group_hint [text/1..5 protocol paragraphs]
    text/1 is in BOTH. Without overlap handling, sequential application
    creates dangling reviewer_replaced_by chain → walker can't resolve →
    all of text/1..5 lost.

    Fix Option B from spec.md AC-13: drop the conflicting MERGE; let the
    group fire cleanly. Heading (text/0) attaches via heading_path, not
    via merge.
    """
    raw = _raw_with_section_and_paragraphs()
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(
                page_no=15,
                member_refs=["#/texts/0", "#/texts/1"],
                kind="merge",
                rationale="Heading + first paragraph",
            )
        ],
        group_hints=[
            _MergeHint(
                page_no=15,
                member_refs=["#/texts/1", "#/texts/2", "#/texts/3",
                             "#/texts/4", "#/texts/5"],
                kind="continued_paragraph",
                rationale="5-paragraph treatment protocol",
            )
        ],
    )

    counts = apply_llm_overlays_inplace(raw, overlay)

    # Merge dropped because of overlap.
    assert counts.get("hints_skipped_overlap", 0) == 1
    assert counts["merges_applied"] == 0
    # Group applied normally.
    assert counts["groups_applied"] == 1

    # Heading element (text/0) is NOT marked replaced — survives standalone.
    assert "reviewer_replaced_by" not in raw["texts"][0]

    # Group's first member (text/1) gets the combined text from all 5
    # group members.
    combined_text = raw["texts"][1]["text"]
    assert "Ticks should be removed" in combined_text          # text/1
    assert "fine-tipped tweezers" in combined_text             # text/2
    assert "Dispose of removed ticks" in combined_text         # text/3
    assert "pathogen transmission risk" in combined_text       # text/4
    assert "Institute tick prophylaxis" in combined_text       # text/5

    # texts/2..5 marked replaced_by texts/1, walker will skip them.
    for i in range(2, 6):
        assert raw["texts"][i].get("reviewer_replaced_by") == "#/texts/1"


def test_d15_safety_warning_outside_overlap_still_merged_when_no_conflict():
    """Page 15 has ALSO ``merge[193, 194]`` (last group para +
    pyrethroid warning). Group covered 189..193; 193 is the overlap
    point. If we drop overlapping merges naively, BOTH merges (the
    [188,189] and the [193,194]) get dropped → pyrethroid warning
    stays standalone, which is FINE because it's still informational.

    This test exercises the second merge case — the warning paragraph
    survives as its own chunk (no merge applied, not replaced) so it
    will be picked up by chunker. Acceptable outcome for the user
    safety-critical content."""
    raw = _raw_with_section_and_paragraphs()
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(
                page_no=15,
                member_refs=["#/texts/5", "#/texts/6"],
                kind="merge",
                rationale="Last protocol paragraph + safety warning",
            )
        ],
        group_hints=[
            _MergeHint(
                page_no=15,
                member_refs=["#/texts/1", "#/texts/2", "#/texts/3",
                             "#/texts/4", "#/texts/5"],
                kind="continued_paragraph",
                rationale="5-paragraph protocol",
            )
        ],
    )

    counts = apply_llm_overlays_inplace(raw, overlay)

    # Merge dropped because text/5 overlaps with the group.
    assert counts.get("hints_skipped_overlap", 0) == 1
    assert counts["merges_applied"] == 0
    assert counts["groups_applied"] == 1

    # CRITICAL: pyrethroid warning (text/6) is NOT marked replaced — it
    # survives as its own chunk. Operator querying "pyrethroid cat"
    # WILL find it.
    assert "reviewer_replaced_by" not in raw["texts"][6]
    assert "pyrethroids" in raw["texts"][6]["text"]


def test_d15_redundant_hints_with_identical_members_handled():
    """Page-12 reproduction: LLM emits both a merge AND a group with
    IDENTICAL members [caption, picture]. Sprint 4.6 dropped one of
    them as overlap (1 applied + 1 skipped). Sprint 4.6.1 D-17 now
    skips BOTH because they contain a picture — chunker's pictures
    branch resolves the caption natively and emits an image_caption
    chunk, which is the right shape. Both behaviors prevent the
    dangling-chain bug — but D-17's outcome is cleaner.
    """
    raw = {
        "texts": [
            {
                "self_ref": "#/texts/0", "label": "caption",
                "text": "Figure 2a: Rhipicephalus distribution",
                "content_role": "caption", "prov": [{"page_no": 12}],
            },
        ],
        "tables": [],
        "pictures": [
            {
                "self_ref": "#/pictures/0", "label": "picture",
                "text": "", "content_role": "image_caption_only",
                "captions": [{"$ref": "#/texts/0"}],
                "prov": [{"page_no": 12}],
            },
        ],
        "groups": [],
        "pages": {"12": {}},
    }
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(page_no=12,
                       member_refs=["#/texts/0", "#/pictures/0"],
                       kind="merge"),
        ],
        group_hints=[
            _MergeHint(page_no=12,
                       member_refs=["#/texts/0", "#/pictures/0"],
                       kind="definition_block"),
        ],
    )
    counts = apply_llm_overlays_inplace(raw, overlay)
    # D-16 subsumes one of the identical hints, D-17 skips the survivor
    # because it contains a picture. Either way: nothing applied,
    # picture stays intact for the chunker's native pictures branch.
    assert counts["merges_applied"] == 0
    assert counts["groups_applied"] == 0
    total_skipped = (
        counts.get("hints_skipped_table_or_picture", 0)
        + counts.get("hints_skipped_subsumed", 0)
    )
    assert total_skipped == 2
    # Picture NOT marked replaced → chunker's native path resolves
    # caption via picture.captions[] and emits image_caption chunk.
    assert "reviewer_replaced_by" not in raw["pictures"][0]


def test_d15_non_overlapping_hints_all_apply():
    """Sanity counter-test: when hints don't overlap, all apply
    normally. Guards against the fix being too aggressive."""
    raw = _raw_with_section_and_paragraphs()
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(page_no=15,
                       member_refs=["#/texts/5", "#/texts/6"],
                       kind="merge"),
        ],
        group_hints=[
            _MergeHint(page_no=15,
                       member_refs=["#/texts/1", "#/texts/2"],
                       kind="continued_paragraph"),
        ],
    )
    counts = apply_llm_overlays_inplace(raw, overlay)
    assert counts["merges_applied"] == 1
    assert counts["groups_applied"] == 1
    assert counts.get("hints_skipped_overlap", 0) == 0
