"""LangChain-based chunker tuned for veterinary PDFs (plan §5).

Two key invariants from §0.4:
  - Tables MUST not be split (a 1xN row of dosages would lose species mapping).
  - Each chunk gets `heading_path` (for citations) and `source_hash` (sha256
    of text, for incremental re-indexing in Phase 3).
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from uuid import UUID

from langchain_text_splitters import RecursiveCharacterTextSplitter

from vetdoc.infrastructure.parsers.docling_parser import (
    ParsedDocument,
    ParsedElement,
    ParsedPage,
)

logger = logging.getLogger(__name__)


@dataclass
class ChunkOut:
    """Result of chunking — stays close to the chunks DB row shape.

    Structured-content chunks (master + children) use the same dataclass:
    `id` is pre-generated in Python so master/child linkage works before
    flush; the 6 nullable `structured_content_*` fields carry the metadata
    that ends up in chunk_metadata table (see migration 0005).
    """

    # `index` defaults to 0 so structured_chunker can build children before
    # assigning the document-wide index. Existing chunkers always pass it.
    index: int = 0
    text: str = ""
    content_type: str = ""
    page_start: int = 0
    page_end: int = 0
    bbox: dict | None = None
    heading_path: list[str] = field(default_factory=list)
    source_hash: str = ""

    # When set, persist as chunks.id; otherwise the ORM generates one. Pre-set
    # only when other chunks in the same batch need to reference this one
    # (master → children link via parent_chunk_id).
    id: UUID | None = None

    # Structured-content metadata (specs/phase-1-structured-content §FR-SC4).
    # All nullable — regular chunks leave them None.
    structured_content_id: UUID | None = None
    structured_content_kind: str | None = None
    structured_content_role: str | None = None  # "master" | "child"
    structured_content_index: int | None = None
    parent_chunk_id: UUID | None = None
    structure: dict | None = None  # only on master chunks


class LangChainChunker:
    """Splits each page into chunks while:
      • keeping tables atomic (one chunk per table, never split mid-row),
      • carrying heading_path forward so every chunk knows its section,
      • computing source_hash for incremental indexing.

    Configurable size; defaults sized for multilingual-e5-large (512 tokens
    nominal — we use chars as a cheap proxy at ~4 chars/token).

    Sprint 4.6.1 D-18: ``min_text_chunk_chars`` filters RAG-useless
    text chunks (orphan intros like "Therapy includes:", splitter head
    fragments like "Table 1: Overview"). Image-caption chunks bypass
    the filter — Phase 1 design emits ~40-char per-figure chunks for
    "what does Figure X show?" retrieval. Tables also bypass — even a
    short table row block carries the column-header context.
    """

    # D-18: drop a `text` chunk shorter than this. Tuned to filter
    # caption/intro fragments without dropping legitimate short
    # paragraphs (e.g. one-line warnings). 60 chars ≈ 10 words ≈ the
    # floor below which a chunk has too little entity context to be
    # retrievable.
    MIN_TEXT_CHUNK_CHARS = 60

    def __init__(
        self,
        chunk_size: int = 1800,    # ~450 tokens
        chunk_overlap: int = 200,
        separators: list[str] | None = None,
    ) -> None:
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            separators=separators
            or [
                "\n\n",      # paragraph break
                "\n",        # line break
                ". ", "? ", "! ",
                "; ",
                ", ",
                " ",
                "",
            ],
            length_function=len,
            keep_separator=True,
        )

    def chunk_document(self, parsed: ParsedDocument) -> list[ChunkOut]:
        """Walk pages in order, maintain heading_path, emit ChunkOut list."""
        # Lazy import — avoid cycle (structured_chunker imports ChunkOut from here).
        from vetdoc.infrastructure.chunking.structured_chunker import (
            build_structured_chunks,
        )

        chunks: list[ChunkOut] = []
        heading_path: list[str] = []
        chunk_index = 0

        # Subsection buffer: a heading and the paragraphs/lists that follow it
        # accumulate here so a whole subsection (a decorative sub-heading like
        # "Environment" + its body) becomes ONE chunk instead of fragmenting
        # into one-chunk-per-paragraph. The buffer flushes when the next
        # heading, an atomic element (table / image / structured), or the page
        # boundary closes the subsection. Oversized buffers still split via the
        # text splitter, so the chunk-size ceiling is preserved.
        buf_parts: list[str] = []
        buf_page: ParsedPage | None = None
        buf_anchor: ParsedElement | None = None

        def flush_buffer() -> None:
            nonlocal chunk_index, buf_page, buf_anchor
            parts = [p for p in buf_parts if p.strip()]
            page_ref, anchor = buf_page, buf_anchor
            buf_parts.clear()
            buf_page = None
            buf_anchor = None
            if not parts or page_ref is None or anchor is None:
                return
            merged = "\n\n".join(parts).strip()
            for piece in self.splitter.split_text(merged):
                text = piece.strip()
                if not text:
                    continue
                # Sprint 4.6.1 D-18: drop tiny `text` chunks that carry no
                # useful retrieval context (splitter head fragments, orphan
                # intros, boilerplate URLs). A merged subsection clears this
                # easily; a lone short heading with no body is dropped here —
                # its text still survives in every child chunk's heading_path.
                if len(text) < self.MIN_TEXT_CHUNK_CHARS:
                    continue
                chunk_index += 1
                chunks.append(
                    self._build_chunk(
                        chunk_index, text, "text", page_ref, anchor, heading_path
                    )
                )

        for page in parsed.pages:
            for elem in page.elements:
                if elem.type == "heading":
                    # Close the previous subsection (uses the OLD heading_path),
                    # then advance the path and seed the new buffer with the
                    # heading text so it travels inside its subsection's chunk.
                    flush_buffer()
                    heading_path = self._update_heading_path(heading_path, elem)
                    htext = elem.text.strip()
                    if htext:
                        buf_parts.append(htext)
                        buf_page = page
                        buf_anchor = elem
                    continue

                if elem.type == "structured" and elem.structure:
                    # Master + N children — defer to structured chunker.
                    # `start_index` becomes the master's index; children are
                    # numbered +1, +2, ... by the structured chunker.
                    flush_buffer()
                    chunk_index += 1
                    structured = build_structured_chunks(
                        structure=elem.structure,
                        narrative=elem.text,
                        page_start=page.page_number,
                        page_end=page.page_number,
                        bbox=elem.bbox,
                        heading_path=heading_path,
                        start_index=chunk_index,
                    )
                    chunks.extend(structured)
                    # Master got chunk_index; children got +1..+N. Advance
                    # the running counter past all of them.
                    chunk_index += len(structured) - 1
                    continue

                if elem.type == "table":
                    # Atomic — one chunk per table. Breaks the subsection run.
                    flush_buffer()
                    chunk_index += 1
                    chunks.append(
                        self._build_chunk(
                            chunk_index, elem.text, "table", page, elem, heading_path
                        )
                    )
                    continue

                if elem.type == "image_caption":
                    # Atomic — breaks the subsection run.
                    flush_buffer()
                    if not elem.text.strip():
                        continue
                    chunk_index += 1
                    chunks.append(
                        self._build_chunk(
                            chunk_index, elem.text, "image_caption", page, elem, heading_path
                        )
                    )
                    continue

                # Paragraphs / lists — accumulate into the subsection buffer.
                if not elem.text.strip():
                    continue
                if buf_page is None:
                    buf_page = page
                    buf_anchor = elem
                buf_parts.append(elem.text.strip())

            # Page boundary closes the subsection — keeps page citations clean
            # and matches the list-buffer page-flush in
            # ``_parsed_document_from_raw`` (a subsection spanning two pages is
            # emitted as two chunks rather than one cross-page chunk).
            flush_buffer()

        logger.info("chunker: %d pages → %d chunks", parsed.page_count, len(chunks))
        return chunks

    @staticmethod
    def _update_heading_path(current: list[str], heading: ParsedElement) -> list[str]:
        """Maintain a Markdown-like outline. A heading at level N replaces the
        path from index N-1 onward and appends the new title."""
        level = max(1, heading.level or 1)
        truncated = current[: level - 1]
        return truncated + [heading.text.strip()]

    @staticmethod
    def _build_chunk(
        index: int,
        text: str,
        content_type: str,
        page: ParsedPage,
        elem: ParsedElement,
        heading_path: list[str],
    ) -> ChunkOut:
        return ChunkOut(
            index=index,
            text=text,
            content_type=content_type,
            page_start=page.page_number,
            page_end=page.page_number,
            bbox=elem.bbox,
            heading_path=list(heading_path),  # copy
            source_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )
