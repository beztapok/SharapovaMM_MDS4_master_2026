"""Sprint 2 of specs/phase-1-structured-content.

Tests for build_structured_chunks — the pure transformation from a validated
structure dict into master + children ChunkOut entries.

For each kind we verify:
  * Master chunk shape (id, content_type, role=master, full structure preserved)
  * Children count and content
  * parent_chunk_id wiring (every child points at master.id)
  * structured_content_id shared across the whole group
  * Page/heading/bbox propagation
  * source_hash present and unique per child
"""

from __future__ import annotations

from vetdoc.infrastructure.chunking.structured_chunker import (
    ChunkOut,
    build_structured_chunks,
)


# ───────────────────── helpers ─────────────────────


def _common_kwargs() -> dict:
    return {
        "narrative": "Numbered protocol text suitable for the master chunk.",
        "page_start": 27,
        "page_end": 27,
        "bbox": {"l": 10, "t": 100, "r": 200, "b": 50, "coord_origin": "BOTTOMLEFT"},
        "heading_path": ["Chapter 5", "5.3 Pharmacology", "5.3.1 Amoxicillin"],
    }


def _assert_master_shape(master: ChunkOut, kind: str):
    assert master.content_type == f"structured_{kind}_master"
    assert master.structured_content_kind == kind
    assert master.structured_content_role == "master"
    assert master.structured_content_index is None
    assert master.parent_chunk_id is None
    assert master.structure is not None
    assert master.heading_path == [
        "Chapter 5", "5.3 Pharmacology", "5.3.1 Amoxicillin"
    ]
    assert master.page_start == 27
    assert master.source_hash  # not empty


def _assert_children_linked_to_master(
    chunks: list[ChunkOut], kind: str, expected_n: int
):
    master = chunks[0]
    children = chunks[1:]
    assert len(children) == expected_n
    for ch in children:
        assert ch.structured_content_role == "child"
        assert ch.structured_content_kind == kind
        assert ch.structured_content_id == master.structured_content_id
        assert ch.parent_chunk_id == master.id
        assert ch.heading_path == master.heading_path
        assert ch.page_start == master.page_start
        assert ch.structure is None  # only master carries full JSON


# ───────────────────── decision_tree ─────────────────────


def test_decision_tree_master_plus_outcomes():
    structure = {
        "kind": "decision_tree",
        "data": {
            "topic": "Canine deworming",
            "root_node_id": 1,
            "nodes": [
                {"id": 1, "question": "Indoor only?", "yes": "A", "no": 2},
                {"id": 2, "question": "Goes outdoors?", "yes": 3, "no": "A"},
                {"id": 3, "question": "Eats prey?", "yes": "C", "no": 4},
                {"id": 4, "question": "Eats raw meat?", "yes": "C", "no": "B"},
            ],
            "outcomes": [
                {"id": "A", "label": "Group A", "summary": "1-2/yr"},
                {"id": "B", "label": "Group B", "summary": "4/yr"},
                {"id": "C", "label": "Group C", "summary": "4-12/yr"},
                {"id": "D", "label": "Group D", "summary": "monthly"},  # unreachable
            ],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    _assert_master_shape(chunks[0], "decision_tree")
    _assert_children_linked_to_master(chunks, "decision_tree", expected_n=4)


def test_decision_tree_outcome_text_inlines_conditions():
    """Group A outcome should have a tight 'IF X AND Y → Group A: ...' text."""
    structure = {
        "kind": "decision_tree",
        "data": {
            "topic": "x",
            "root_node_id": 1,
            "nodes": [
                {"id": 1, "question": "Indoor only?", "yes": "A", "no": "B"},
            ],
            "outcomes": [
                {"id": "A", "label": "Group A", "summary": "1-2/yr"},
                {"id": "B", "label": "Group B", "summary": "4/yr"},
            ],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    a_child = next(c for c in chunks[1:] if c.structured_content_index == 0)
    assert "IF" in a_child.text
    assert "Indoor only?" in a_child.text
    assert "YES" in a_child.text
    assert "Group A" in a_child.text
    assert "1-2/yr" in a_child.text


def test_decision_tree_unreachable_outcome_still_chunked():
    """If walk finds no path, child still emitted (without conditions)."""
    structure = {
        "kind": "decision_tree",
        "data": {
            "topic": "x",
            "root_node_id": 1,
            "nodes": [{"id": 1, "question": "?", "yes": "A", "no": "A"}],
            "outcomes": [
                {"id": "A", "label": "A", "summary": "go A"},
                {"id": "Z", "label": "Z", "summary": "unreachable"},
            ],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    z_child = next(c for c in chunks[1:] if c.structured_content_index == 1)
    assert "Z: unreachable" in z_child.text
    # No "IF ... → " prefix on unreachable outcomes
    assert not z_child.text.startswith("IF")


# ───────────────────── procedure ─────────────────────


def test_procedure_master_plus_steps():
    structure = {
        "kind": "procedure",
        "data": {
            "topic": "CPR for cats",
            "preconditions": ["unconscious"],
            "steps": [
                {"index": 1, "action": "Confirm arrest", "duration": "10s"},
                {"index": 2, "action": "Start compressions", "duration": "2 min"},
                {"index": 3, "action": "Establish airway"},
            ],
            "termination_criteria": ["ROSC"],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    _assert_master_shape(chunks[0], "procedure")
    _assert_children_linked_to_master(chunks, "procedure", expected_n=3)
    step1 = chunks[1]
    assert "Step 1" in step1.text
    assert "Confirm arrest" in step1.text
    assert "Duration: 10s" in step1.text
    assert step1.structured_content_index == 1


def test_procedure_step_without_optional_fields():
    structure = {
        "kind": "procedure",
        "data": {
            "topic": "x",
            "steps": [{"index": 1, "action": "do it"}],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    step1 = chunks[1]
    assert "do it" in step1.text
    assert "Duration" not in step1.text  # no duration shown
    assert "Notes" not in step1.text


# ───────────────────── matrix ─────────────────────


def test_matrix_master_plus_cells():
    structure = {
        "kind": "matrix",
        "data": {
            "topic": "Drug interactions",
            "row_axis": "Drug A",
            "col_axis": "Drug B",
            "cells": [
                {"row": "amoxicillin", "col": "metronidazole", "value": "safe"},
                {"row": "ketoconazole", "col": "warfarin", "value": "contraindicated",
                 "note": "potentiates"},
            ],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    _assert_master_shape(chunks[0], "matrix")
    _assert_children_linked_to_master(chunks, "matrix", expected_n=2)
    cell0 = chunks[1]
    assert "amoxicillin" in cell0.text
    assert "metronidazole" in cell0.text
    assert "safe" in cell0.text
    cell1 = chunks[2]
    assert "Note: potentiates" in cell1.text


# ───────────────────── conditional_dosing ─────────────────────


def test_conditional_dosing_master_plus_base_plus_modifiers():
    structure = {
        "kind": "conditional_dosing",
        "data": {
            "drug": "metronidazole",
            "species": ["cat", "dog"],
            "base_dose": {"amount": "15", "unit": "mg/kg", "route": "PO", "frequency": "q12h"},
            "modifiers": [
                {"condition": "renal_insufficiency",
                 "adjustment": {"amount": "7.5", "unit": "mg/kg"},
                 "rationale": "reduced clearance"},
                {"condition": "puppy_under_8_weeks",
                 "adjustment": {"frequency": "q24h"}},
            ],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    _assert_master_shape(chunks[0], "conditional_dosing")
    # 1 base + 2 modifiers = 3 children
    _assert_children_linked_to_master(chunks, "conditional_dosing", expected_n=3)
    base = chunks[1]
    assert "metronidazole" in base.text
    assert "15 mg/kg" in base.text
    assert "q12h" in base.text
    assert "cat, dog" in base.text
    mod1 = chunks[2]
    assert "renal_insufficiency" in mod1.text
    assert "7.5 mg/kg" in mod1.text  # adjustment applied
    assert "Rationale: reduced clearance" in mod1.text
    mod2 = chunks[3]
    assert "puppy_under_8_weeks" in mod2.text
    # frequency overridden; amount/route kept from base
    assert "q24h" in mod2.text
    assert "15 mg/kg" in mod2.text


def test_conditional_dosing_no_modifiers():
    """A bare dose with no modifiers still emits 1 base child."""
    structure = {
        "kind": "conditional_dosing",
        "data": {
            "drug": "amoxicillin",
            "species": ["cat"],
            "base_dose": {"amount": "10-20", "unit": "mg/kg",
                          "route": "PO", "frequency": "q8-12h"},
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    _assert_children_linked_to_master(chunks, "conditional_dosing", expected_n=1)


# ───────────────────── differential ─────────────────────


def test_differential_master_plus_items():
    structure = {
        "kind": "differential",
        "data": {
            "presentation": "icterus in cat",
            "differentials": [
                {"diagnosis": "hepatic lipidosis", "likelihood": "high",
                 "indicators": ["obesity", "anorexia"]},
                {"diagnosis": "FIP", "likelihood": "medium",
                 "indicators": ["young age"]},
                {"diagnosis": "cholangitis", "likelihood": "medium"},
            ],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    _assert_master_shape(chunks[0], "differential")
    _assert_children_linked_to_master(chunks, "differential", expected_n=3)
    item = chunks[1]
    assert "icterus in cat" in item.text
    assert "hepatic lipidosis" in item.text
    assert "high likelihood" in item.text
    assert "obesity" in item.text


def test_differential_without_indicators():
    structure = {
        "kind": "differential",
        "data": {
            "presentation": "x",
            "differentials": [{"diagnosis": "y", "likelihood": "rare"}],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    item = chunks[1]
    assert "Indicators" not in item.text


# ───────────────────── correlation ─────────────────────


def test_correlation_master_plus_effects():
    structure = {
        "kind": "correlation",
        "data": {
            "topic": "Hypoadrenocorticism",
            "trigger": "Addison's disease",
            "effects": [
                {"parameter": "Na", "direction": "decrease"},
                {"parameter": "K", "direction": "increase"},
                {"parameter": "Na/K_ratio", "threshold": "<27"},
            ],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    _assert_master_shape(chunks[0], "correlation")
    _assert_children_linked_to_master(chunks, "correlation", expected_n=3)
    na_child = chunks[1]
    assert "Addison's disease" in na_child.text
    assert "Na" in na_child.text
    assert "↓" in na_child.text  # decrease arrow
    k_child = chunks[2]
    assert "↑" in k_child.text
    ratio_child = chunks[3]
    assert "threshold: <27" in ratio_child.text


# ───────────────────── life_cycle ─────────────────────


def test_life_cycle_emits_master_only_no_children():
    """Curator decision 2026-06: a life-cycle figure is a single VLM image
    description, so it yields ONE chunk — the master narrative — with NO
    per-stage / per-transition / per-zoonotic children that would over-fragment
    one diagram into ~12 tiny rows. See _MASTER_ONLY_KINDS in structured_chunker.
    """
    structure = {
        "kind": "life_cycle",
        "data": {
            "organism": "Toxocara canis",
            "primary_host": "dog",
            "hosts": ["dog", "small_mammals", "human"],
            "zoonotic": True,
            "stages": [
                {"id": "egg", "location": "environment", "duration": "years"},
                {"id": "adult", "location": "dog_intestine"},
            ],
            "transitions": [
                {"from_stage": "egg", "to_stage": "dog",
                 "mechanism": "ingestion"},
            ],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    assert len(chunks) == 1
    _assert_master_shape(chunks[0], "life_cycle")
    assert chunks[0].structured_content_role == "master"
    assert not any(
        c.content_type.endswith(("_stage", "_transition", "_zoonotic"))
        for c in chunks
    )


# ───────────────────── geographic_distribution ─────────────────────


def test_geo_dist_emits_master_only_no_children():
    """Curator decision 2026-06: a distribution map is a single VLM image
    description → master only, no per-area / per-variant children."""
    structure = {
        "kind": "geographic_distribution",
        "data": {
            "organism": "Echinococcus granulosus",
            "scope": "Europe",
            "variants": [
                {"name": "sheep strain", "prevalence": "high",
                 "areas": ["Spain", "Italy", "Greece"]},
                {"name": "pig strain", "prevalence": "high",
                 "areas": ["Finland", "Russia (north)"]},
            ],
        },
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    assert len(chunks) == 1
    _assert_master_shape(chunks[0], "geographic_distribution")
    assert not any(
        c.content_type.endswith(("_area", "_variant")) for c in chunks
    )


# ───────────────────── group invariants ─────────────────────


def test_all_children_share_structured_content_id():
    """One element → one sc_id shared across master + every child."""
    structure = {
        "kind": "procedure",
        "data": {"topic": "x", "steps": [
            {"index": 1, "action": "a"},
            {"index": 2, "action": "b"},
        ]},
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    sc_id = chunks[0].structured_content_id
    assert sc_id is not None
    assert all(c.structured_content_id == sc_id for c in chunks)


def test_master_id_is_unique_across_calls():
    """Two separate elements must not collide on master.id (uuid4)."""
    structure = {
        "kind": "procedure",
        "data": {"topic": "x", "steps": [{"index": 1, "action": "a"}]},
    }
    c1 = build_structured_chunks(structure=structure, **_common_kwargs())
    c2 = build_structured_chunks(structure=structure, **_common_kwargs())
    assert c1[0].id != c2[0].id
    assert c1[0].structured_content_id != c2[0].structured_content_id


def test_source_hash_distinct_per_chunk():
    """Each child's text → unique sha256 → no two children should collide on
    source_hash (otherwise incremental re-indexing would lose data)."""
    structure = {
        "kind": "procedure",
        "data": {"topic": "x", "steps": [
            {"index": 1, "action": "first"},
            {"index": 2, "action": "second"},
            {"index": 3, "action": "third"},
        ]},
    }
    chunks = build_structured_chunks(structure=structure, **_common_kwargs())
    hashes = [c.source_hash for c in chunks]
    assert len(hashes) == len(set(hashes))  # all unique
    assert all(len(h) == 64 for h in hashes)  # sha256 hex
