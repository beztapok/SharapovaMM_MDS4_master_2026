"""Sprint 2: citation extraction + grounding validation + child→master.

These are pure functions over Pydantic-shaped data — no Bedrock, no DB.
The hardest case (FR-3 child→master upgrade) is the regression target:
without it, citations point to atomic per-area facts (`[..., p.14]`
matching one per-country chunk) instead of the parent map narrative.
"""

from __future__ import annotations

from vetdoc_agent.core.citation import (
    extract_citations,
    grounding_summary,
    to_dicts,
    validate_grounding,
)
from vetdoc_agent.core.retriever import RetrievedChunk


def _ch(
    id_: str, *, title: str = "Worm Control", page_start: int = 14,
    page_end: int = 14, content_type: str = "text",
    pulled_as_master: bool = False, triggered_by_child: str | None = None,
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=id_, document="x",
        metadata={
            "document_title": title,
            "page_start": page_start,
            "page_end": page_end,
            "content_type": content_type,
        },
        distance=0.1,
        pulled_as_master=pulled_as_master,
        triggered_by_child=triggered_by_child,
    )


# ── extract_citations ──────────────────────────────────────────────────────


def test_extract_simple_citation():
    text = "Згідно з джерелом [Worm Control, Cestodes, p.14-15] лікують..."
    cits = extract_citations(text)
    assert len(cits) == 1
    c = cits[0]
    assert c.document_title == "Worm Control"
    assert c.heading_path == "Cestodes"
    assert c.page_start == 14
    assert c.page_end == 15


def test_extract_single_page_no_range():
    text = "[Book, Chapter 3, p.42]"
    cits = extract_citations(text)
    assert cits[0].page_start == 42
    assert cits[0].page_end == 42


def test_extract_en_dash_in_page_range():
    text = "[Book, Sec, p.10–12]"  # em-dash variant
    cits = extract_citations(text)
    assert cits[0].page_start == 10
    assert cits[0].page_end == 12


def test_extract_heading_with_internal_commas():
    """Multi-comma heading should join everything between first comma
    and `, p.` as the heading_path."""
    text = "[Book, Chapter 3, Subsection 3.2, p.42]"
    cits = extract_citations(text)
    assert cits[0].document_title == "Book"
    assert cits[0].heading_path == "Chapter 3, Subsection 3.2"


def test_extract_heading_optional():
    """`[Title, p.X]` without heading — LLM sometimes omits the middle
    field on short references. Parser returns None for missing heading."""
    text = "[Worm Control, p.14]"
    cits = extract_citations(text)
    assert cits[0].document_title == "Worm Control"
    assert cits[0].heading_path is None


def test_extract_deduplicates_repeated_citations():
    """LLM often repeats the same citation across multiple sentences."""
    text = (
        "Перше твердження [Worm Control, Cestodes, p.14]. "
        "Друге твердження [Worm Control, Cestodes, p.14]."
    )
    cits = extract_citations(text)
    assert len(cits) == 1


def test_extract_returns_empty_on_no_citations():
    assert extract_citations("Просто текст без джерел.") == []
    assert extract_citations("") == []


def test_extract_ignores_brackets_without_page_marker():
    """`[some bracketed text]` without `p.X` should NOT be a citation."""
    assert extract_citations("[important note] but no page") == []


# ── validate_grounding ─────────────────────────────────────────────────────


def test_grounded_when_title_and_page_match():
    chunks = [_ch("c1", title="Worm Control", page_start=14, page_end=15)]
    cits = extract_citations("[Worm Control, X, p.14-15]")
    validated = validate_grounding(cits, chunks)
    assert validated[0].matched_chunk_id == "c1"


def test_ungrounded_when_no_chunk_matches_page():
    chunks = [_ch("c1", page_start=20)]
    cits = extract_citations("[Worm Control, X, p.14]")
    validated = validate_grounding(cits, chunks)
    assert validated[0].matched_chunk_id is None


def test_grounded_when_title_is_substring_match():
    """LLM may abbreviate 'ESCCAP Worm Control Guideline' to 'Worm Control'
    or vice versa. Either substring direction counts."""
    chunks = [_ch("c1", title="ESCCAP Worm Control Guideline 2024",
                  page_start=14)]
    cits = extract_citations("[Worm Control, X, p.14]")
    validated = validate_grounding(cits, chunks)
    assert validated[0].matched_chunk_id == "c1"


def test_grounded_with_page_overlap_not_exact():
    """Citation `p.14` against chunk `page_start=12, page_end=16` —
    overlapping interval, should be grounded."""
    chunks = [_ch("c1", page_start=12, page_end=16)]
    cits = extract_citations("[Worm Control, X, p.14]")
    validated = validate_grounding(cits, chunks)
    assert validated[0].matched_chunk_id == "c1"


# ── FR-3 child → master upgrade ────────────────────────────────────────────


def test_child_citation_upgraded_to_master_via_triggered_link():
    """When a citation matches a structured child chunk AND its master is
    in the chunks list with explicit triggered_by_child link, the citation
    rewrites to point at the master."""
    child = _ch(
        "italy_chunk",
        page_start=14, page_end=14,
        content_type="structured_geographic_distribution_area",
    )
    master = _ch(
        "geo_master",
        page_start=14, page_end=14,
        content_type="structured_geographic_distribution_master",
        pulled_as_master=True,
        triggered_by_child="italy_chunk",
    )
    cits = extract_citations("[Worm Control, X, p.14]")
    validated = validate_grounding(cits, [child, master])

    assert validated[0].matched_chunk_id == "geo_master"
    assert validated[0].resolved_to_master is True


def test_child_citation_upgraded_via_fallback_same_page_master():
    """Master might already be in top-K (not via pull-up) → no
    triggered_by_child link. Fallback: any structured_*_master on the
    same page wins."""
    child = _ch(
        "child1",
        page_start=14,
        content_type="structured_geographic_distribution_area",
    )
    master = _ch(
        "master_topk",
        page_start=14,
        content_type="structured_geographic_distribution_master",
        # No pulled_as_master flag — was in original top-K
    )
    cits = extract_citations("[Worm Control, X, p.14]")
    validated = validate_grounding(cits, [child, master])
    assert validated[0].matched_chunk_id == "master_topk"
    assert validated[0].resolved_to_master is True


def test_child_citation_stays_on_child_when_no_master_available():
    """If retriever didn't pull master AND no other master is on the
    same page, citation stays on the child — better than ungrounded."""
    child = _ch(
        "lonely_child", page_start=14,
        content_type="structured_geographic_distribution_area",
    )
    cits = extract_citations("[Worm Control, X, p.14]")
    validated = validate_grounding(cits, [child])
    assert validated[0].matched_chunk_id == "lonely_child"
    assert validated[0].resolved_to_master is False


def test_non_structured_chunk_does_not_trigger_master_logic():
    """Plain text chunks should NOT get the master-upgrade — they're the
    citable unit themselves."""
    chunk = _ch("plain", page_start=14, content_type="text")
    cits = extract_citations("[Worm Control, X, p.14]")
    validated = validate_grounding(cits, [chunk])
    assert validated[0].matched_chunk_id == "plain"
    assert validated[0].resolved_to_master is False


# ── grounding_summary + to_dicts ───────────────────────────────────────────


def test_summary_counts_grounded_vs_ungrounded():
    chunks = [_ch("c1", page_start=14)]
    cits = extract_citations(
        "[Worm Control, X, p.14] and [Other Book, Y, p.99]"
    )
    validate_grounding(cits, chunks)
    summary = grounding_summary(cits)
    assert summary["citation_count"] == 2
    assert summary["grounded_count"] == 1
    assert summary["ungrounded_count"] == 1
    assert summary["all_grounded"] is False


def test_summary_all_grounded_flag():
    chunks = [_ch("c1", page_start=14)]
    cits = extract_citations("[Worm Control, X, p.14]")
    validate_grounding(cits, chunks)
    assert grounding_summary(cits)["all_grounded"] is True


def test_to_dicts_returns_json_friendly_records():
    chunks = [_ch("c1", page_start=14)]
    cits = extract_citations("[Worm Control, X, p.14]")
    validate_grounding(cits, chunks)
    dicts = to_dicts(cits)
    assert dicts == [{
        "raw": "[Worm Control, X, p.14]",
        "document_title": "Worm Control",
        "heading_path": "X",
        "page_start": 14,
        "page_end": 14,
        "matched_chunk_id": "c1",
        "resolved_to_master": False,
    }]
