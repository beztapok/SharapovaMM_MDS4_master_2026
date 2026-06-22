"""Phase 5 Sprint 4.6.1 — regression tests for D-16 (subsumption) + D-17
(skip table/picture hints).

D-16: when an LLM merge_hint is a strict SUPERSET of a group_hint (or
vice versa), the smaller hint should be dropped — keeping the larger
preserves more context. ESCCAP GL3 page 5 evidence: merge ``[21..26]``
(intro + 5 bullets) and group ``[22..26]`` (5 bullets only). Without
subsumption, group fires first and merge gets dropped as overlap →
intro paragraph stranded as a 41-char "External parasites are
important because:" RAG-useless chunk.

D-17: when an LLM hint contains a table or picture, skip it. The
chunker's NATIVE table/picture paths already (a) inline caption from
``captions: [{$ref: …}]``, (b) call ``collect_footnotes_for_table`` to
fold footnote markers into cells, (c) render via
``render_table_to_markdown``. LLM overlay interferes — caption gets
hosted in a text element which then the LangChain splitter chops at
chunk-size boundary, leaving "Table 1: Overview…" 41-char standalone
chunks. Let the chunker do its native job.
"""

from __future__ import annotations

from vetdoc.application.llm_curator_overlay import (
    LLMOverlay,
    _MergeHint,
    apply_llm_overlays_inplace,
)


def _make_text(self_ref: str, text: str, page: int = 5) -> dict:
    return {
        "self_ref": self_ref,
        "label": "text",
        "text": text,
        "content_role": "body_text",
        "prov": [{"page_no": page}],
    }


def _make_table(self_ref: str, page: int = 5) -> dict:
    return {
        "self_ref": self_ref,
        "label": "table",
        "text": "",
        "content_role": "table",
        "prov": [{"page_no": page}],
        "data": {
            "num_rows": 2, "num_cols": 1,
            "table_cells": [
                {"start_row_offset_idx": 0, "end_row_offset_idx": 1,
                 "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                 "text": "Header", "column_header": True},
                {"start_row_offset_idx": 1, "end_row_offset_idx": 2,
                 "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                 "text": "Row1", "column_header": False},
            ],
        },
    }


# ---------------------------------------------------------------------------
# D-16 — Subsumption (smaller hint dropped when wholly contained in larger)
# ---------------------------------------------------------------------------


def test_d16_smaller_group_subsumed_by_larger_merge():
    """Page-5 case: merge[21..26] ⊃ group[22..26]. Group is dropped,
    merge applies → intro+bullets in one chunk. Without this, sequential
    overlap detection drops the merge (because group claims 22..26
    first), leaving the intro paragraph orphaned as a 41-char fragment.
    """
    raw = {
        "texts": [
            _make_text("#/texts/21", "External parasites are important because:"),
            _make_text("#/texts/22", "They may cause cutaneous lesions"),
            _make_text("#/texts/23", "They can induce immunopathological responses"),
            _make_text("#/texts/24", "They can transmit pathogens"),
            _make_text("#/texts/25", "They may be zoonotic"),
            _make_text("#/texts/26", "They may interfere with the bond"),
        ],
        "tables": [], "pictures": [], "groups": [],
        "pages": {"5": {}},
    }
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(page_no=5,
                       member_refs=["#/texts/21", "#/texts/22", "#/texts/23",
                                    "#/texts/24", "#/texts/25", "#/texts/26"],
                       kind="merge"),
        ],
        group_hints=[
            _MergeHint(page_no=5,
                       member_refs=["#/texts/22", "#/texts/23", "#/texts/24",
                                    "#/texts/25", "#/texts/26"],
                       kind="bullet_list"),
        ],
    )
    counts = apply_llm_overlays_inplace(raw, overlay)

    # Group SUBSUMED by merge → dropped without consuming claim.
    assert counts.get("hints_skipped_subsumed", 0) == 1
    # Merge applied: intro + 5 bullets in text/21.
    assert counts["merges_applied"] == 1
    combined = raw["texts"][0]["text"]
    assert "important because" in combined
    assert "cutaneous lesions" in combined
    assert "interfere" in combined
    # 22..26 all replaced into 21.
    for i in range(1, 6):
        assert raw["texts"][i].get("reviewer_replaced_by") == "#/texts/21"


def test_d16_identical_member_sets_drop_one():
    """When merge AND group reference identical text members,
    subsumption marks one as redundant; the other applies. (When the
    members include a table/picture, D-17 takes precedence and skips
    BOTH — see test_d17_skip_picture_plus_caption_hint.)"""
    raw = {
        "texts": [
            _make_text("#/texts/1", "First paragraph."),
            _make_text("#/texts/2", "Second paragraph."),
        ],
        "tables": [], "pictures": [], "groups": [],
        "pages": {"5": {}},
    }
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(page_no=5, member_refs=["#/texts/1", "#/texts/2"], kind="merge"),
        ],
        group_hints=[
            _MergeHint(page_no=5, member_refs=["#/texts/1", "#/texts/2"], kind="continued_paragraph"),
        ],
    )
    counts = apply_llm_overlays_inplace(raw, overlay)

    applied_total = counts["merges_applied"] + counts["groups_applied"]
    assert applied_total == 1
    assert counts.get("hints_skipped_subsumed", 0) == 1


# ---------------------------------------------------------------------------
# D-17 — Skip hints that include a table or picture
# ---------------------------------------------------------------------------


def test_d17_skip_caption_plus_table_hint():
    """ESCCAP GL3 page 5: LLM emits merge[caption text, table]. Skipping
    lets the chunker's native ``tables`` branch resolve the caption from
    ``tables[*].captions`` AND fold footnotes via
    ``collect_footnotes_for_table`` — strictly better than overlay's
    text-host approach which the LangChain splitter then chops at the
    1800-char boundary, orphaning the caption as a 41-char chunk."""
    raw = {
        "texts": [
            _make_text("#/texts/27", "Table 1: External parasites taxonomy"),
        ],
        "tables": [_make_table("#/tables/0", page=5)],
        "pictures": [], "groups": [],
        "pages": {"5": {}},
    }
    # Add captions ref so the chunker's native path would find it.
    raw["tables"][0]["captions"] = [{"$ref": "#/texts/27"}]

    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(page_no=5, member_refs=["#/texts/27", "#/tables/0"], kind="merge"),
        ],
    )
    counts = apply_llm_overlays_inplace(raw, overlay)

    # Hint skipped because it touches a table.
    assert counts.get("hints_skipped_table_or_picture", 0) == 1
    assert counts["merges_applied"] == 0
    # Caption text NOT mutated by overlay.
    assert raw["texts"][0]["text"] == "Table 1: External parasites taxonomy"
    # Table NOT marked replaced — native chunker path will yield it.
    assert "reviewer_replaced_by" not in raw["tables"][0]


def test_d17_skip_table_plus_footnotes_hint():
    """ESCCAP GL3 page 11: merge[tables/5, footnote1, footnote2, footnote3].
    Chunker's native table path already calls
    ``collect_footnotes_for_table`` + ``render_table_to_markdown(footnotes=...)``
    to inline footnote definitions into cells. Overlay would write
    plain text concat → loses cell-inlining semantics. Skip."""
    raw = {
        "texts": [
            _make_text("#/texts/126", "* Note 1 about transmission", page=11),
            _make_text("#/texts/127", "** Note 2 about vector", page=11),
            _make_text("#/texts/128", "† Note 3 about confidence", page=11),
        ],
        "tables": [_make_table("#/tables/5", page=11)],
        "pictures": [], "groups": [],
        "pages": {"11": {}},
    }
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(
                page_no=11,
                member_refs=["#/tables/5", "#/texts/126", "#/texts/127", "#/texts/128"],
                kind="merge",
            ),
        ],
    )
    counts = apply_llm_overlays_inplace(raw, overlay)
    assert counts.get("hints_skipped_table_or_picture", 0) == 1
    # Footnotes not marked replaced — chunker's collect_footnotes will see them.
    for text_idx in range(3):
        assert "reviewer_replaced_by" not in raw["texts"][text_idx]


def test_d17_skip_picture_plus_caption_hint():
    """ESCCAP GL3 page 12: merge[caption text, picture]. Chunker's
    pictures branch resolves caption via ``pictures[*].captions`` and
    emits an ``image_caption`` chunk. Skipping the hint lets that
    happen instead of forcing the overlay to host the caption (which
    then the chunker can't reach via the picture path)."""
    raw = {
        "texts": [
            _make_text("#/texts/130", "Figure 2a: Rhipicephalus distribution", page=12),
        ],
        "tables": [],
        "pictures": [{
            "self_ref": "#/pictures/0", "label": "picture", "text": "",
            "content_role": "image_caption_only",
            "captions": [{"$ref": "#/texts/130"}],
            "prov": [{"page_no": 12}],
        }],
        "groups": [],
        "pages": {"12": {}},
    }
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(page_no=12, member_refs=["#/texts/130", "#/pictures/0"], kind="merge"),
        ],
    )
    counts = apply_llm_overlays_inplace(raw, overlay)
    assert counts.get("hints_skipped_table_or_picture", 0) == 1
    assert counts["merges_applied"] == 0


def test_d17_text_only_hint_still_applies():
    """Sanity counter-test: text-only hints are NOT affected by D-17 —
    they continue to apply normally (no table or picture members)."""
    raw = {
        "texts": [
            _make_text("#/texts/1", "Paragraph one."),
            _make_text("#/texts/2", "Paragraph two."),
        ],
        "tables": [], "pictures": [], "groups": [],
        "pages": {"5": {}},
    }
    overlay = LLMOverlay(
        merge_hints=[
            _MergeHint(page_no=5, member_refs=["#/texts/1", "#/texts/2"], kind="merge"),
        ],
    )
    counts = apply_llm_overlays_inplace(raw, overlay)
    assert counts.get("hints_skipped_table_or_picture", 0) == 0
    assert counts["merges_applied"] == 1
    assert "Paragraph one" in raw["texts"][0]["text"]
    assert "Paragraph two" in raw["texts"][0]["text"]
