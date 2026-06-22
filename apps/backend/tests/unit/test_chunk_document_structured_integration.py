"""Sprint 5 of specs/phase-1-structured-content.

End-to-end-of-chunker test: feed a synthetic parsed.json shape (the kind
parse_pdf would write) through _parsed_document_from_raw + LangChainChunker
and assert the master+children chunks come out correctly with full metadata.

This isolates the chunking pipeline from VLM (mocked via direct injection
into the synthetic dict) and from the DB (no persist layer). The persist
layer is covered by the api integration smoke; the VLM call is covered by
test_vlm_structured_parse.

Why this test exists: Sprint 4 wired ParsedElement.structure → chunker
dispatch → persist of new metadata columns. There's no other test that
exercises this whole path in one go.
"""

from __future__ import annotations

from vetdoc.application.chunk_document import _parsed_document_from_raw
from vetdoc.infrastructure.chunking.langchain_chunker import LangChainChunker


# ───────────────────── fixture builder ─────────────────────


def _synthetic_parsed_raw(structure: dict, narrative: str) -> dict:
    """Mimic the parts of Docling's parsed.json our chunker reads. One picture
    with a vlm_description carrying structure + narrative — the same shape
    Sprint 1's describe_structured() writes into vlm_description."""
    return {
        "schema_name": "DoclingDocument",
        "version": "1.0.0",
        "body": {
            "children": [
                {"$ref": "#/texts/0"},  # heading
                {"$ref": "#/pictures/0"},
            ]
        },
        "texts": [
            {
                "label": "section_header",
                "text": "5.3 Deworming Protocols",
                "level": 1,
                "prov": [{"page_no": 27, "bbox": {"l": 0, "t": 800, "r": 100, "b": 780}}],
                "self_ref": "#/texts/0",
            },
        ],
        "tables": [],
        "pictures": [
            {
                "self_ref": "#/pictures/0",
                "caption_text": "Figure 5.3.1: Deworming decision tree",
                "captions": [],
                "prov": [{"page_no": 27, "bbox": {"l": 50, "t": 700, "r": 500, "b": 200}}],
                "vlm_description": {
                    "text": narrative,
                    "structure": structure,
                },
            }
        ],
        "groups": [],
    }


# ───────────────────── tests ─────────────────────


def test_synthetic_decision_tree_picture_becomes_master_plus_outcomes():
    structure = {
        "kind": "decision_tree",
        "data": {
            "topic": "Canine deworming",
            "root_node_id": 1,
            "nodes": [
                {"id": 1, "question": "Indoor only?", "yes": "A", "no": 2},
                {"id": 2, "question": "Eats prey?", "yes": "C", "no": "B"},
            ],
            "outcomes": [
                {"id": "A", "label": "Group A", "summary": "1-2/yr"},
                {"id": "B", "label": "Group B", "summary": "4/yr"},
                {"id": "C", "label": "Group C", "summary": "4-12/yr"},
            ],
        },
    }
    narrative = (
        "Numbered protocol for deworming dogs based on lifestyle exposure..."
    )
    raw = _synthetic_parsed_raw(structure, narrative)

    parsed = _parsed_document_from_raw(raw)
    # Expect one ParsedElement of type='structured' on page 27
    page = parsed.pages[26]  # 0-indexed but parsed.pages indexed by page_number
    structured_elems = [e for e in page.elements if e.type == "structured"]
    assert len(structured_elems) == 1
    elem = structured_elems[0]
    assert elem.structure == structure
    # Caption is prepended to narrative so it's not lost
    assert "Figure 5.3.1" in elem.text
    assert "Numbered protocol" in elem.text

    chunks = LangChainChunker().chunk_document(parsed)
    # Heading + master + 3 outcomes = 4 chunks (heading doesn't create a chunk
    # itself; it just updates heading_path)
    masters = [c for c in chunks if c.structured_content_role == "master"]
    children = [c for c in chunks if c.structured_content_role == "child"]
    assert len(masters) == 1
    assert len(children) == 3

    master = masters[0]
    assert master.structured_content_kind == "decision_tree"
    assert master.content_type == "structured_decision_tree_master"
    assert master.structure == structure
    assert master.heading_path == ["5.3 Deworming Protocols"]
    assert master.page_start == 27

    for ch in children:
        assert ch.structured_content_id == master.structured_content_id
        assert ch.parent_chunk_id == master.id
        assert ch.structured_content_kind == "decision_tree"
        assert ch.content_type == "structured_decision_tree_outcome"
        assert ch.heading_path == master.heading_path
        assert ch.page_start == 27
        assert ch.structure is None  # only master


def test_picture_without_structure_falls_back_to_image_caption():
    """When VLM extracts only narrative (no structure), pipeline keeps the
    legacy image_caption path."""
    raw = _synthetic_parsed_raw(
        structure=None,  # type: ignore[arg-type]  # explicit absent
        narrative="A clinical photo of Malassezia colonies on Sabouraud agar.",
    )
    # Remove structure field entirely (vs. setting it to None) — closer to
    # the actual VLM behavior when describe_image (not describe_structured)
    # was called.
    del raw["pictures"][0]["vlm_description"]["structure"]

    parsed = _parsed_document_from_raw(raw)
    page = parsed.pages[26]
    image_caption_elems = [e for e in page.elements if e.type == "image_caption"]
    structured_elems = [e for e in page.elements if e.type == "structured"]
    assert len(image_caption_elems) == 1
    assert len(structured_elems) == 0
    # caption is bolded, narrative follows
    assert "**Figure 5.3.1" in image_caption_elems[0].text
    assert "Malassezia colonies" in image_caption_elems[0].text


def test_chunk_indices_are_sequential_through_structured_group():
    """After a structured master+children block, subsequent chunks must
    continue the index counter — gap or duplicate would break the
    chunks.uq_chunks_document_index constraint at persist."""
    structure = {
        "kind": "procedure",
        "data": {
            "topic": "x",
            "steps": [
                {"index": 1, "action": "first"},
                {"index": 2, "action": "second"},
            ],
        },
    }
    raw = _synthetic_parsed_raw(structure, "Step-by-step description.")
    # Add a paragraph AFTER the picture to verify continuity
    raw["body"]["children"].append({"$ref": "#/texts/1"})
    raw["texts"].append(
        {
            "label": "paragraph",
            "text": "Trailing paragraph after the structured picture.",
            "prov": [{"page_no": 27, "bbox": {"l": 0, "t": 100, "r": 100, "b": 50}}],
            "self_ref": "#/texts/1",
        }
    )

    parsed = _parsed_document_from_raw(raw)
    chunks = LangChainChunker().chunk_document(parsed)
    indices = [c.index for c in chunks]
    # 1 master + 2 procedure children + 1 trailing paragraph = 4 chunks,
    # indices 1..4 contiguous
    assert indices == sorted(indices)
    assert len(set(indices)) == len(indices)  # no duplicates
    assert indices[0] == 1
    assert indices[-1] == len(chunks)
