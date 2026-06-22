"""Phase 5 Sprint 4.6.1 — regression test for D-18 (min-chunk-size filter).

The LangChain splitter can produce sub-chunk-size head fragments when
splitting a large paragraph at `\\n\\n` boundaries. E.g. text/27 on
ESCCAP GL3 page 5 was 2039 chars (caption + table after D-14 fix);
splitter at 1800-char chunk_size cut between caption and table → first
piece "Table 1: Overview of parasitic arthropods" (41 chars). That
fragment has zero RAG retrievability — no medical entities, no
context. Drop chunks below a threshold (except image_caption type,
which is intentionally short by Phase 1 design).
"""

from __future__ import annotations

from vetdoc.infrastructure.chunking.langchain_chunker import LangChainChunker
from vetdoc.infrastructure.parsers.docling_parser import (
    ParsedDocument,
    ParsedElement,
    ParsedPage,
)


def _make_doc(*elements: ParsedElement, page: int = 1) -> ParsedDocument:
    text = "\n".join(e.text for e in elements)
    return ParsedDocument(
        page_count=1,
        pages=[ParsedPage(page_number=page, text=text, markdown=text,
                          elements=list(elements))],
        full_markdown=text,
        raw_json={},
    )


def test_chunks_below_min_size_dropped():
    """A 30-char paragraph chunk gets filtered out as RAG-noise."""
    doc = _make_doc(
        ParsedElement(type="paragraph", text="Therapy includes:"),  # 17 chars
        ParsedElement(type="paragraph", text="Long medical content discussing the proper "
                      "treatment protocol with sufficient detail to satisfy "
                      "the minimum chunk size threshold."),
    )
    chunker = LangChainChunker()
    chunks = chunker.chunk_document(doc)
    # Short intro dropped, only the meaningful long one survives.
    texts = [c.text for c in chunks]
    assert not any("Therapy includes:" in t and len(t) < 60 for t in texts)
    assert any("Long medical content" in t for t in texts)


def test_image_caption_short_chunks_preserved():
    """Phase 1 image_caption pattern emits ~40-char chunks per figure.
    These are intentional (for figure-search retrieval) and must
    survive the min-size filter."""
    doc = _make_doc(
        ParsedElement(type="image_caption", text="Figure 1: Ctenocephalides felis life cycle"),
    )
    chunker = LangChainChunker()
    chunks = chunker.chunk_document(doc)
    # Tiny image_caption survives — Phase 1 design.
    assert any("Figure 1" in c.text for c in chunks)


def test_splitter_head_fragment_dropped():
    """Reproduce ESCCAP GL3 page 5: splitter creates a tiny "Table 1:
    Overview" head fragment from a large caption+table paragraph. The
    fragment is below threshold → dropped. The table-body remainder
    survives. (Ideal behavior — D-17 prevents this case at overlay
    level, but D-18 is the safety net.)"""
    big_paragraph = (
        "Table 1: Overview of parasitic arthropods\n\n"
        + "| col1 | col2 |\n| --- | --- |\n"
        + "\n".join(f"| row{i}_a | row{i}_b |" for i in range(200))  # padding
    )
    # 200 rows ≈ 4000 chars → splitter will split
    doc = _make_doc(ParsedElement(type="paragraph", text=big_paragraph))
    chunker = LangChainChunker()
    chunks = chunker.chunk_document(doc)
    # No 41-char "Table 1: Overview" sub-chunk in the output.
    for c in chunks:
        if "Table 1: Overview" in c.text and len(c.text) < 60:
            raise AssertionError(
                f"Found undersized splitter head fragment: {c.text!r}"
            )
