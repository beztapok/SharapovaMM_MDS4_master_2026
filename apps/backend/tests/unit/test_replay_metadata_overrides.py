"""Regression test: apply_region_hints must NOT wipe reviewer markup.

Background: parse_pages.element_overrides is the append-only history of all
reviewer actions (Include/Exclude toggles, label changes, region re-parses).
Region-hints are replayed by their own pipeline when apply_region_hints runs,
but the OTHER override types (inclusion_toggle, type_change) used to live
ONLY in parsed.json — so every region-hint apply silently wiped them when
it rebuilt parsed.json from parsed.original.json.

The user reported: "I spent days marking 42 pages with Include/Exclude.
Every re-chunk loses all of it." This module tests the fix:
_replay_metadata_overrides re-applies non-region overrides onto a freshly-
loaded parsed.json.
"""

from __future__ import annotations

from vetdoc.workers.parsing_tasks import (
    _replay_cached_region_hint,
    _replay_metadata_overrides,
)


def _parsed_with(items: list[dict]) -> dict:
    return {
        "texts": items,
        "tables": [],
        "pictures": [],
    }


def test_inclusion_toggle_excludes_item():
    """User clicked Exclude on a paragraph → parsed.json must show False."""
    parsed = _parsed_with([
        {"self_ref": "#/texts/5", "text": "References", "label": "text"},
    ])
    overrides = [
        {
            "override_type": "inclusion_toggle",
            "self_ref": "#/texts/5",
            "include_in_chunks": False,
            "created_at": "2026-05-17T10:00:00Z",
        },
    ]
    stats = _replay_metadata_overrides(parsed, overrides)
    assert stats["inclusion_replayed"] == 1
    assert parsed["texts"][0]["reviewer_include_in_chunks"] is False
    assert parsed["texts"][0]["reviewer_override"] is True


def test_inclusion_toggle_force_includes_meta_item():
    """User clicked Include on a META-classified item → True wins."""
    parsed = _parsed_with([
        {
            "self_ref": "#/texts/7",
            "text": "* important note",
            "label": "footnote",
            "content_role": "footnote",
        },
    ])
    overrides = [{
        "override_type": "inclusion_toggle",
        "self_ref": "#/texts/7",
        "include_in_chunks": True,
        "created_at": "2026-05-17T11:00:00Z",
    }]
    _replay_metadata_overrides(parsed, overrides)
    assert parsed["texts"][0]["reviewer_include_in_chunks"] is True


def test_latest_record_wins_when_user_toggles_twice():
    """Append-only history: the LATEST inclusion record for a self_ref
    overrides earlier ones (user clicked Exclude then changed mind → Include)."""
    parsed = _parsed_with([
        {"self_ref": "#/texts/9", "text": "x", "label": "text"},
    ])
    overrides = [
        {"override_type": "inclusion_toggle", "self_ref": "#/texts/9",
         "include_in_chunks": False, "created_at": "2026-05-17T10:00:00Z"},
        {"override_type": "inclusion_toggle", "self_ref": "#/texts/9",
         "include_in_chunks": True,  "created_at": "2026-05-17T12:00:00Z"},
    ]
    stats = _replay_metadata_overrides(parsed, overrides)
    assert stats["inclusion_replayed"] == 1  # one item, latest wins
    assert parsed["texts"][0]["reviewer_include_in_chunks"] is True


def test_type_change_updates_label():
    """type_change records re-apply the new label after replay."""
    parsed = _parsed_with([
        {"self_ref": "#/texts/3", "text": "Some heading", "label": "text"},
    ])
    overrides = [{
        "override_type": "type_change",
        "self_ref": "#/texts/3",
        "new_value": "section_header",
        "created_at": "2026-05-17T10:00:00Z",
    }]
    stats = _replay_metadata_overrides(parsed, overrides)
    assert stats["type_replayed"] == 1
    assert parsed["texts"][0]["label"] == "section_header"


def test_region_hints_are_ignored_by_metadata_replay():
    """region_hint records have their OWN apply pipeline — this helper must
    NOT touch them, otherwise we'd double-process region hints."""
    parsed = _parsed_with([
        {"self_ref": "#/texts/1", "text": "x", "label": "text"},
    ])
    overrides = [{
        "override_type": "region_hint",
        "self_ref": "#/texts/1",
        "bbox": {"l": 0, "t": 0, "r": 100, "b": 100},
        "expected_type": "paragraph",
        "processing_mode": "ocr_only",
        "created_at": "2026-05-17T10:00:00Z",
    }]
    stats = _replay_metadata_overrides(parsed, overrides)
    assert stats == {
        "inclusion_replayed": 0,
        "type_replayed": 0,
        "skipped_stale": 0,
    }
    # Item must be untouched
    assert "reviewer_include_in_chunks" not in parsed["texts"][0]
    assert parsed["texts"][0]["label"] == "text"


def test_stale_overrides_are_skipped_silently():
    """If an override references a self_ref that no longer exists in
    parsed.json (e.g. it was replaced by a region_hint), skip silently —
    don't crash, count it for audit only."""
    parsed = _parsed_with([
        {"self_ref": "#/texts/1", "text": "alive", "label": "text"},
    ])
    overrides = [{
        "override_type": "inclusion_toggle",
        "self_ref": "#/texts/9999",
        "include_in_chunks": False,
        "created_at": "2026-05-17T10:00:00Z",
    }]
    stats = _replay_metadata_overrides(parsed, overrides)
    assert stats["skipped_stale"] == 1
    assert stats["inclusion_replayed"] == 0


def test_many_overrides_across_kinds_all_applied():
    """Real-world scale: user toggled exclude on dozens of items across
    texts/tables/pictures — every reachable one gets re-applied."""
    parsed = {
        "texts": [
            {"self_ref": f"#/texts/{i}", "text": f"x{i}", "label": "text"}
            for i in range(10)
        ],
        "tables": [
            {"self_ref": "#/tables/0", "text": "", "label": "data_table"},
        ],
        "pictures": [
            {"self_ref": "#/pictures/0", "label": "picture"},
        ],
    }
    overrides = (
        # Exclude every text item
        [
            {"override_type": "inclusion_toggle",
             "self_ref": f"#/texts/{i}",
             "include_in_chunks": False,
             "created_at": f"2026-05-17T10:0{i}:00Z"}
            for i in range(10)
        ]
        # Plus include the picture (forces a META item into chunks)
        + [
            {"override_type": "inclusion_toggle",
             "self_ref": "#/pictures/0",
             "include_in_chunks": True,
             "created_at": "2026-05-17T11:00:00Z"},
        ]
    )
    stats = _replay_metadata_overrides(parsed, overrides)
    assert stats["inclusion_replayed"] == 11
    # Spot-check
    assert all(t["reviewer_include_in_chunks"] is False for t in parsed["texts"])
    assert parsed["pictures"][0]["reviewer_include_in_chunks"] is True


def test_empty_overrides_is_noop():
    parsed = _parsed_with([
        {"self_ref": "#/texts/1", "text": "x", "label": "text"},
    ])
    stats = _replay_metadata_overrides(parsed, [])
    assert stats == {
        "inclusion_replayed": 0,
        "type_replayed": 0,
        "skipped_stale": 0,
    }
    assert "reviewer_include_in_chunks" not in parsed["texts"][0]


# ──────────── _replay_cached_region_hint (cache short-circuit) ───────────────


def test_replay_cached_region_hint_inserts_text_from_cache():
    """A cached OCR result must be inserted into parsed.json without any
    VLM/Tesseract call. This is the path used to restore other pages'
    re-parsed flowcharts when apply_region_hints runs on a different page."""
    parsed = {"texts": [], "tables": [], "pictures": []}
    hint = {
        "hint_id": "abc-123",
        "bbox": {"l": 50, "t": 100, "r": 200, "b": 80},
        "expected_type": "paragraph",
        "processing_mode": "ocr_only",
        "cached_result": {
            "extracted_text": "Reproductive status: pregnant bitches may pass...",
            "extracted_structure": None,
            "extra_meta": {"processor": "tesseract", "langs": "eng"},
            "expected_type": "paragraph",
            "mode": "ocr_only",
        },
    }
    res = _replay_cached_region_hint(parsed, hint, page_no=26)
    assert res is not None
    assert res["self_ref"] == "#/texts/0"
    # New text item appended with the cached text + reviewer markers
    assert len(parsed["texts"]) == 1
    new_item = parsed["texts"][0]
    assert new_item["reviewer_inserted"] is True
    assert new_item["from_hint_id"] == "abc-123"
    assert "pregnant bitches" in new_item["text"]
    # cache_hit flag in reparse_meta for audit
    assert new_item["reparse_meta"].get("cache_hit") is True


def test_replay_cached_region_hint_creates_picture_for_structured_kind():
    """When cache has a structured result (decision_tree, life_cycle, etc.),
    the replay must use the picture path, not the text path."""
    parsed = {"texts": [], "tables": [], "pictures": []}
    hint = {
        "hint_id": "xyz-456",
        "bbox": {"l": 60, "t": 700, "r": 540, "b": 200},
        "expected_type": "flowchart",
        "processing_mode": "vlm_describe",
        "cached_result": {
            "extracted_text": "Decision: indoor cat → group A",
            "extracted_structure": {
                "kind": "decision_tree",
                "data": {
                    "topic": "deworming",
                    "root_node_id": 1,
                    "nodes": [{"id": 1, "question": "indoor?",
                               "yes": "A", "no": "B"}],
                    "outcomes": [
                        {"id": "A", "label": "Group A", "summary": "1-2/yr"},
                        {"id": "B", "label": "Group B", "summary": "4/yr"},
                    ],
                },
            },
            "extra_meta": {"processor": "bedrock_vlm"},
            "expected_type": "flowchart",
            "mode": "vlm_describe",
        },
    }
    res = _replay_cached_region_hint(parsed, hint, page_no=9)
    assert res is not None
    # Routed to pictures because structure is non-null
    assert res["self_ref"] == "#/pictures/0"
    assert len(parsed["pictures"]) == 1
    assert len(parsed["texts"]) == 0
    new_pic = parsed["pictures"][0]
    assert new_pic["vlm_description"]["structure"]["kind"] == "decision_tree"


def test_replay_cached_region_hint_skips_when_no_cache():
    """Hint without cached_result returns None — caller skips (no VLM)."""
    parsed = {"texts": [], "tables": [], "pictures": []}
    hint = {
        "hint_id": "no-cache",
        "bbox": {"l": 0, "t": 100, "r": 50, "b": 0},
        "expected_type": "paragraph",
        "processing_mode": "ocr_only",
        # cached_result deliberately absent
    }
    assert _replay_cached_region_hint(parsed, hint, page_no=5) is None
    assert parsed["texts"] == []


def test_replay_cached_region_hint_skips_empty_cached_text():
    """Defensive: cache present but text empty → skip rather than emit
    a zero-length chunk that confuses RAG."""
    parsed = {"texts": [], "tables": [], "pictures": []}
    hint = {
        "hint_id": "blank-cache",
        "bbox": {"l": 0, "t": 50, "r": 10, "b": 0},
        "cached_result": {
            "extracted_text": "",
            "extracted_structure": None,
            "extra_meta": {},
            "expected_type": "paragraph",
            "mode": "ocr_only",
        },
    }
    assert _replay_cached_region_hint(parsed, hint, page_no=1) is None
    assert parsed["texts"] == []
