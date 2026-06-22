"""Phase 5 Sprint 4.5 — LLM curator overlay tests.

Locks the contract for the LLM-authoritative chunking pivot:

  * Role verdicts ≥ 0.85 confidence overwrite content_role (so chunker's
    META filter respects LLM decision).
  * Merge + group hints concatenate text into the first member; siblings
    get ``reviewer_replaced_by`` so walker skips them.
  * Curator override (``reviewer_override=True`` or explicit
    ``reviewer_include_in_chunks``) ALWAYS wins — overlay refuses to
    touch those items.
  * No-op when overlay is empty (chunker sees identical raw).
"""

from __future__ import annotations

import pytest

from vetdoc.application.llm_curator_overlay import (
    LLM_AUTO_APPLY_THRESHOLD,
    LLMOverlay,
    _MergeHint,
    _RoleVerdict,
    apply_llm_overlays_inplace,
)


def _make_raw(*, texts=None, tables=None, pictures=None):
    return {
        "body": {"children": []},
        "texts": texts or [],
        "tables": tables or [],
        "pictures": pictures or [],
        "groups": [],
    }


# ─────────────────────── Role auto-flip ─────────────────────────────────────


class TestRoleAutoFlip:
    def test_high_confidence_overrides_heuristic_role(self):
        """LLM says body_text with conf 0.95, item was tagged
        header_footer by heuristic → content_role flipped to body_text."""
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/0", "content_role": "header_footer", "text": "Treatment"},
        ])
        overlay = LLMOverlay(role_verdicts=[
            _RoleVerdict("#/texts/0", "section_header", 0.95, "header_footer"),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        assert raw["texts"][0]["content_role"] == "section_header"
        assert raw["texts"][0]["llm_auto_applied_role"] is True
        assert raw["texts"][0]["llm_auto_applied_from_role"] == "header_footer"
        assert counts["roles_flipped"] == 1

    def test_low_confidence_does_not_override(self):
        """LLM verdict with conf < 0.85 → role NOT changed. Heuristic
        fallback used. (Curator review queue covers low-conf items.)"""
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/0", "content_role": "body_text", "text": "x"},
        ])
        overlay = LLMOverlay(role_verdicts=[
            _RoleVerdict("#/texts/0", "header_footer", 0.6, "body_text"),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        # content_role unchanged
        assert raw["texts"][0]["content_role"] == "body_text"
        assert "llm_auto_applied_role" not in raw["texts"][0]
        assert counts["roles_flipped"] == 0

    def test_threshold_boundary_inclusive(self):
        """Confidence exactly at 0.85 → applied (>= comparison)."""
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/0", "content_role": "body_text", "text": "x"},
        ])
        overlay = LLMOverlay(role_verdicts=[
            _RoleVerdict("#/texts/0", "section_header", 0.85, "body_text"),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        assert raw["texts"][0]["content_role"] == "section_header"
        assert counts["roles_flipped"] == 1

    def test_curator_override_wins(self):
        """Item with ``reviewer_override=True`` is curator-touched →
        overlay refuses to flip role."""
        raw = _make_raw(texts=[
            {
                "self_ref": "#/texts/0",
                "content_role": "body_text",
                "text": "x",
                "reviewer_override": True,
            },
        ])
        overlay = LLMOverlay(role_verdicts=[
            _RoleVerdict("#/texts/0", "header_footer", 0.95, "body_text"),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        # role NOT touched
        assert raw["texts"][0]["content_role"] == "body_text"
        assert "llm_auto_applied_role" not in raw["texts"][0]
        assert counts["roles_flipped"] == 0
        assert counts["hints_skipped_curator_override"] == 1

    def test_curator_explicit_inclusion_blocks_auto_flip(self):
        """Curator set ``reviewer_include_in_chunks=False`` → their
        intent is explicit, overlay leaves them alone."""
        raw = _make_raw(texts=[
            {
                "self_ref": "#/texts/0",
                "content_role": "body_text",
                "text": "x",
                "reviewer_include_in_chunks": False,
            },
        ])
        overlay = LLMOverlay(role_verdicts=[
            _RoleVerdict("#/texts/0", "body_text", 0.95, "header_footer"),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        assert raw["texts"][0]["content_role"] == "body_text"
        assert counts["roles_flipped"] == 0

    def test_threshold_constant_locked(self):
        """0.85 is the published threshold — changing requires spec change."""
        assert LLM_AUTO_APPLY_THRESHOLD == 0.85


# ─────────────────────── Merge/group combination ────────────────────────────


class TestMergeAndGroupCombination:
    def test_merge_hint_combines_texts(self):
        """Two consecutive elements' texts joined into first member's
        text; second marked replaced."""
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/0", "text": "Melarsomine protocol..."},
            {"self_ref": "#/texts/1", "text": "Wolbachia adjunct note..."},
        ])
        overlay = LLMOverlay(merge_hints=[
            _MergeHint(page_no=1, member_refs=["#/texts/0", "#/texts/1"],
                       kind="merge", rationale="adjunct context"),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        # First item now has combined text
        assert raw["texts"][0]["text"] == "Melarsomine protocol...\n\nWolbachia adjunct note..."
        assert raw["texts"][0]["applied_llm_hints"] == ["merge"]
        assert raw["texts"][0]["llm_combined_from"] == ["#/texts/0", "#/texts/1"]
        # Second item marked replaced — walker.walk_pages will skip it
        assert raw["texts"][1]["reviewer_replaced_by"] == "#/texts/0"
        assert raw["texts"][1]["llm_combined_into"] == "#/texts/0"
        assert counts["merges_applied"] == 1

    def test_group_hint_treated_same_as_merge(self):
        """Group hints (Roman lists, definition blocks) combine the
        same way as merges — both produce single chunks."""
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/0", "text": "I. Method one"},
            {"self_ref": "#/texts/1", "text": "II. Method two"},
        ])
        overlay = LLMOverlay(group_hints=[
            _MergeHint(page_no=1, member_refs=["#/texts/0", "#/texts/1"],
                       kind="roman_ordered_list", rationale=None),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        assert raw["texts"][0]["text"] == "I. Method one\n\nII. Method two"
        assert raw["texts"][0]["applied_llm_hints"] == ["roman_ordered_list"]
        assert raw["texts"][1]["reviewer_replaced_by"] == "#/texts/0"
        assert counts["groups_applied"] == 1

    def test_missing_member_skips_combination(self):
        """If a hint refs a self_ref that doesn't exist in raw, skip
        the whole hint (graceful)."""
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/0", "text": "alone"},
        ])
        overlay = LLMOverlay(merge_hints=[
            _MergeHint(page_no=1, member_refs=["#/texts/0", "#/texts/missing"],
                       kind="merge"),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        # Item untouched
        assert raw["texts"][0]["text"] == "alone"
        assert "applied_llm_hints" not in raw["texts"][0]
        assert counts["merges_applied"] == 0
        assert counts["hints_skipped_missing_member"] == 1

    def test_curator_override_blocks_combination(self):
        """If ANY member has curator override → skip the whole combo
        (preserves curator's intent for that element)."""
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/0", "text": "first", "reviewer_override": True},
            {"self_ref": "#/texts/1", "text": "second"},
        ])
        overlay = LLMOverlay(merge_hints=[
            _MergeHint(page_no=1, member_refs=["#/texts/0", "#/texts/1"],
                       kind="merge"),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        assert raw["texts"][0]["text"] == "first"  # unchanged
        assert raw["texts"][1]["text"] == "second"
        assert "reviewer_replaced_by" not in raw["texts"][1]
        assert counts["merges_applied"] == 0
        assert counts["hints_skipped_curator_override"] == 1

    def test_three_member_combo(self):
        """Bullet list of 3 items combines all texts in order."""
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/0", "text": "First bullet"},
            {"self_ref": "#/texts/1", "text": "Second bullet"},
            {"self_ref": "#/texts/2", "text": "Third bullet"},
        ])
        overlay = LLMOverlay(group_hints=[
            _MergeHint(page_no=1,
                       member_refs=["#/texts/0", "#/texts/1", "#/texts/2"],
                       kind="bullet_list"),
        ])

        counts = apply_llm_overlays_inplace(raw, overlay)

        assert raw["texts"][0]["text"] == "First bullet\n\nSecond bullet\n\nThird bullet"
        assert raw["texts"][1]["reviewer_replaced_by"] == "#/texts/0"
        assert raw["texts"][2]["reviewer_replaced_by"] == "#/texts/0"
        assert counts["groups_applied"] == 1


# ─────────────────────── No-op when overlay empty ───────────────────────────


class TestEmptyOverlay:
    def test_empty_overlay_no_mutation(self):
        """has_any=False → function returns zero counts, raw untouched."""
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/0", "content_role": "body_text", "text": "x"},
        ])
        snapshot_before = dict(raw["texts"][0])

        counts = apply_llm_overlays_inplace(raw, LLMOverlay())

        assert raw["texts"][0] == snapshot_before
        assert counts == {
            "roles_flipped": 0,
            "merges_applied": 0,
            "groups_applied": 0,
            "hints_skipped_missing_member": 0,
            "hints_skipped_curator_override": 0,
            # Sprint 4.6 D-15 — overlap counter
            "hints_skipped_overlap": 0,
            # Sprint 4.6.1 D-16 — subsumption counter
            "hints_skipped_subsumed": 0,
            # Sprint 4.6.1 D-17 — table/picture skip counter
            "hints_skipped_table_or_picture": 0,
        }


# ─────────────────────── Combined real-world example ────────────────────────


class TestESCCAPMelarsomineWolbachiaScenario:
    """Synthetic page-22-style scenario (originally from PROMPT_MERGE_V1
    few-shot). Two hints overlap on ``#/texts/45``:
      * merge: (45 melarsomine, 46 Wolbachia adjunct)
      * group: (45 melarsomine, 47 Roman II. surgical)

    Sprint 4.6 D-15 / AC-13 contract change: overlapping hints no
    longer BOTH apply (that produced dangling ``reviewer_replaced_by``
    chains the walker can't resolve — see ESCCAP GL3 page 15 loss of
    the entire Treatment section, plan.md §11 D-15). The first applied
    hint claims its members; the second is skipped with
    ``hints_skipped_overlap``.

    Application order: groups before merges (groups encode bigger
    structural units, less likely to be redundant). The "loser" hint
    is the merge in this case.
    """

    def test_overlap_drops_conflicting_merge(self):
        raw = _make_raw(texts=[
            {"self_ref": "#/texts/45", "text": "Melarsomine 2.5 mg/kg IM..."},
            {"self_ref": "#/texts/46", "text": "Wolbachia: doxycycline 10 mg/kg..."},
            {"self_ref": "#/texts/47", "text": "II. Surgical extraction..."},
        ])
        overlay = LLMOverlay(
            merge_hints=[
                _MergeHint(page_no=22,
                           member_refs=["#/texts/45", "#/texts/46"],
                           kind="merge",
                           rationale="Wolbachia adjunct context"),
            ],
            group_hints=[
                _MergeHint(page_no=22,
                           member_refs=["#/texts/45", "#/texts/47"],
                           kind="roman_ordered_list",
                           rationale="I. + II. methods"),
            ],
        )

        counts = apply_llm_overlays_inplace(raw, overlay)

        # Group applied (groups run before merges in the new ordering).
        assert counts["groups_applied"] == 1
        # Merge dropped — overlaps on #/texts/45.
        assert counts["merges_applied"] == 0
        assert counts["hints_skipped_overlap"] == 1

        # #/texts/45 absorbed #/texts/47 (the group).
        first_text = raw["texts"][0]["text"]
        assert "Melarsomine" in first_text
        assert "Surgical" in first_text
        # #/texts/46 (Wolbachia adjunct) NOT folded in — it stands alone as
        # its own chunk, which keeps the adjunct content findable in
        # retrieval (acceptable degradation; the dangling-chain alternative
        # silently lost everything).
        assert "Wolbachia" not in first_text
        assert "reviewer_replaced_by" not in raw["texts"][1]  # /46 stands alone
        # /47 marked replaced into /45 by the group.
        assert raw["texts"][2]["reviewer_replaced_by"] == "#/texts/45"
