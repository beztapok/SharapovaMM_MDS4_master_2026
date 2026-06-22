"""Docling-based PDF parser.

Wraps Docling's DocumentConverter and exposes a Phase-1 friendly view:
per-page text, element list (with bbox), table count, OCR usage, and
a per-page Markdown rendering for the Parse Review UI.

OWASP A04 — input is treated as untrusted: the upstream upload handler has
already verified the PDF magic bytes and bounded the size, but Docling can
still raise on malformed structures; callers must catch and persist the
error to Document.error rather than letting the worker crash.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import (
    PdfPipelineOptions,
    TesseractCliOcrOptions,
)
from docling.document_converter import DocumentConverter, PdfFormatOption

from vetdoc.infrastructure.parsers.table_render import render_table_to_markdown

logger = logging.getLogger(__name__)


@dataclass
class ParsedElement:
    """A single structural element on a page (paragraph, table, heading, ...)."""

    type: str  # "paragraph" | "table" | "heading" | "image_caption" | "list" | "structured" | "other"
    text: str
    level: int | None = None  # for headings
    rows: int | None = None  # for tables
    cols: int | None = None  # for tables
    bbox: dict[str, float] | None = None  # {l, t, r, b} in PDF points if available
    # Structured content (specs/phase-1-structured-content). When set, `text`
    # holds the narrative and `structure` is the validated VLM JSON; the
    # chunker dispatches to build_structured_chunks instead of splitting.
    structure: dict | None = None


@dataclass
class ParsedPage:
    page_number: int
    text: str
    markdown: str
    elements: list[ParsedElement] = field(default_factory=list)
    ocr_used: bool = False
    ocr_confidence: float | None = None


@dataclass
class ParsedDocument:
    page_count: int
    pages: list[ParsedPage]
    full_markdown: str
    raw_json: dict[str, Any]


class DoclingParser:
    """Phase 1 wrapper around Docling. Configured for veterinary PDFs (mixed
    EN/UK content, possible scans). OCR languages come from settings."""

    def __init__(self, ocr_langs: str = "eng+ukr", do_ocr: bool = True) -> None:
        self.ocr_langs = ocr_langs
        self.do_ocr = do_ocr
        self._converter: DocumentConverter | None = None

    def _build_converter(self) -> DocumentConverter:
        # Use the Tesseract CLI engine (the `tesseract` binary in the image).
        # The default TesseractOcrOptions needs the `tesserocr` C-binding which
        # isn't installed; CLI variant only needs the binary already in PATH.
        lang_list = [l.strip() for l in self.ocr_langs.split("+") if l.strip()]

        pipeline_options = PdfPipelineOptions()
        pipeline_options.do_ocr = self.do_ocr
        pipeline_options.do_table_structure = True
        pipeline_options.ocr_options = TesseractCliOcrOptions(lang=lang_list)

        return DocumentConverter(
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options),
            }
        )

    @property
    def converter(self) -> DocumentConverter:
        if self._converter is None:
            self._converter = self._build_converter()
        return self._converter

    def parse(self, pdf_path: str | Path) -> ParsedDocument:
        """Run Docling. Returns a normalized view per Phase-1 needs.

        Raises whatever Docling raises on malformed input — caller must catch
        and persist to Document.error.
        """
        pdf_path = Path(pdf_path)
        logger.info("DoclingParser: parsing %s", pdf_path)

        result = self.converter.convert(str(pdf_path))
        doc = result.document

        # Full markdown for cross-page Markdown view (used in chunker too)
        full_markdown = doc.export_to_markdown()
        raw_json: dict[str, Any] = doc.export_to_dict()

        # Page count from Docling's pages dict (1-indexed by Docling).
        pages_meta = getattr(doc, "pages", None) or {}
        page_count = len(pages_meta) if pages_meta else self._fallback_page_count(pdf_path)

        # Build per-page view. We bucket elements by their first page reference
        # since Docling's data model places elements with a `prov` list pointing
        # to source pages.
        per_page_text: dict[int, list[str]] = {i: [] for i in range(1, page_count + 1)}
        per_page_elements: dict[int, list[ParsedElement]] = {
            i: [] for i in range(1, page_count + 1)
        }

        # Iterate document items; texts, tables, pictures.
        for item, _level in doc.iterate_items():
            page_no = self._first_page(item)
            if page_no is None or page_no < 1 or page_no > page_count:
                continue

            element = self._normalize_item(item)
            if element is None:
                continue

            per_page_elements[page_no].append(element)
            if element.text:
                per_page_text[page_no].append(element.text)

        # Per-page markdown derived from the elements (lightweight; full doc
        # markdown is also kept on the parent ParsedDocument).
        ocr_used_anywhere = self.do_ocr  # Docling does not currently expose
        # per-page OCR confidence in a stable API, so we mark all pages as OCR
        # only when do_ocr was enabled; per-page confidence will improve once
        # Docling exposes it (tracked in a follow-up).

        pages = []
        for pn in range(1, page_count + 1):
            # Defensive coercion — any non-string sneaking through (e.g. a
            # bound method on a future Docling field shift) becomes "" with
            # a warning, instead of crashing the whole worker.
            texts: list[str] = []
            for t in per_page_text[pn]:
                if isinstance(t, str):
                    texts.append(t)
                else:
                    logger.warning(
                        "non-string in per_page_text[%d]: %r (%s)",
                        pn, t, type(t).__name__,
                    )
            pages.append(
                ParsedPage(
                    page_number=pn,
                    text="\n\n".join(texts),
                    markdown=self._elements_to_markdown(per_page_elements[pn]),
                    elements=per_page_elements[pn],
                    ocr_used=ocr_used_anywhere,
                    ocr_confidence=None,
                )
            )

        logger.info(
            "DoclingParser: parsed %d pages, %d total elements",
            page_count, sum(len(p.elements) for p in pages),
        )
        return ParsedDocument(
            page_count=page_count,
            pages=pages,
            full_markdown=full_markdown,
            raw_json=raw_json,
        )

    # ── Internal helpers ───────────────────────────────────────────────────

    @staticmethod
    def _fallback_page_count(pdf_path: Path) -> int:
        """If Docling's pages dict is empty for some reason, fall back to pypdf."""
        try:
            from pypdf import PdfReader

            return len(PdfReader(str(pdf_path)).pages)
        except Exception as exc:
            logger.warning("Page count fallback failed for %s: %s", pdf_path, exc)
            return 0

    @staticmethod
    def _first_page(item: Any) -> int | None:
        prov = getattr(item, "prov", None)
        if not prov:
            return None
        first = prov[0]
        # Docling's ProvenanceItem has page_no (1-indexed) on most versions.
        page_no = getattr(first, "page_no", None) or getattr(first, "page", None)
        return int(page_no) if page_no else None

    @staticmethod
    def _safe_text(item: Any, attr: str) -> str:
        """Read a Docling text-like attribute defensively.

        Docling has shifted some text accessors (e.g. PictureItem.caption_text)
        from plain attributes to methods between minor versions. Treating a
        bound method as text silently propagates a non-string into the chunk
        pipeline and crashes later at `"\\n\\n".join(...)`. This helper coerces
        callables, drops anything non-stringy, and always returns a stripped str.
        """
        value = getattr(item, attr, None)
        if value is None:
            return ""
        if callable(value):
            try:
                value = value()
            except TypeError:
                # Some methods need a doc parameter (e.g. caption_text(doc));
                # not safe to call from here — skip rather than crash.
                return ""
        if not isinstance(value, str):
            return ""
        return value.strip()

    @staticmethod
    def _bbox(item: Any) -> dict[str, float] | None:
        prov = getattr(item, "prov", None)
        if not prov:
            return None
        bbox = getattr(prov[0], "bbox", None)
        if bbox is None:
            return None
        try:
            return {
                "l": float(bbox.l),
                "t": float(bbox.t),
                "r": float(bbox.r),
                "b": float(bbox.b),
            }
        except Exception:
            return None

    @classmethod
    def _normalize_item(cls, item: Any) -> ParsedElement | None:
        """Map Docling's polymorphic item types into a single ParsedElement shape."""
        cls_name = type(item).__name__.lower()
        bbox = cls._bbox(item)

        # Tables (TableItem)
        if "table" in cls_name:
            data = getattr(item, "data", None)
            rows = cols = None
            if data is not None:
                rows = getattr(data, "num_rows", None)
                cols = getattr(data, "num_cols", None)
            # TableItem.text is usually empty in Docling — render the cell grid
            # into a Markdown table so the chunk text is meaningful for RAG.
            text = cls._safe_text(item, "text")
            if not text and data is not None:
                try:
                    data_dict = data.model_dump() if hasattr(data, "model_dump") else None
                    if data_dict:
                        text = render_table_to_markdown(data_dict)
                except Exception:
                    text = ""
            return ParsedElement(
                type="table", text=text, rows=rows, cols=cols, bbox=bbox
            )

        # Headings (label="section_header" on text items in newer Docling)
        label = getattr(item, "label", None)
        text = cls._safe_text(item, "text")
        if label and "header" in str(label).lower():
            level = getattr(item, "level", None)
            return ParsedElement(
                type="heading", text=text, level=int(level) if level else 1, bbox=bbox
            )

        # Pictures with captions
        if "picture" in cls_name or "image" in cls_name:
            cap = cls._safe_text(item, "caption_text") or text
            return ParsedElement(type="image_caption", text=cap, bbox=bbox)

        # List items
        if label and "list" in str(label).lower():
            return ParsedElement(type="list", text=text, bbox=bbox)

        # Default: paragraph for any TextItem with content
        if text:
            return ParsedElement(type="paragraph", text=text, bbox=bbox)

        return None

    @staticmethod
    def _elements_to_markdown(elements: list[ParsedElement]) -> str:
        out: list[str] = []
        for e in elements:
            if e.type == "heading":
                level = max(1, min(e.level or 1, 6))
                out.append(f"{'#' * level} {e.text}".strip())
            elif e.type == "table":
                out.append(f"_[Table {e.rows or '?'}×{e.cols or '?'}]_\n\n{e.text}")
            elif e.type == "image_caption":
                out.append(f"_[Image]_ {e.text}".rstrip())
            elif e.type == "list":
                out.append(f"- {e.text}")
            else:
                out.append(e.text)
        return "\n\n".join(out)
