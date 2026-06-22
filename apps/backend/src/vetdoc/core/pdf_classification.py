"""Phase 1 UX-polish §13 / FR-UX14 — PDF text-layer auto-detection.

Before invoking Docling, ``parse_pdf`` runs this lightweight pypdf check
to decide whether the document has a usable text layer (text-PDF) or
needs full OCR (scan-PDF). The decision flips ``do_ocr`` on the
Docling pipeline:

  * Text-PDF → ``do_ocr=False`` → fast path, ~1 GiB memory, no
    Tesseract rasterization.
  * Scan-PDF → ``do_ocr=True`` → OCR pipeline, ~1-2 GiB per page,
    but bounded by the per-page streaming parser (FR-UX15).

Sampling strategy: we check the first ``PDF_TYPE_SAMPLE_SIZE`` pages
instead of the whole document. Reasonable assumption: PDF type is
consistent across pages (a 1500-page book is either ALL scan or ALL
text — mixed cases are rare and default to OCR which is safe).

Failure mode: malformed PDFs (broken xref, corrupted headers) raise
inside pypdf — we catch and default to **scan-PDF** classification so
Docling still tries to extract via its more lenient parser.

Pure function — no DB writes, no Docling, no IO except reading the
input PDF path.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pypdf

logger = logging.getLogger(__name__)


# ─────────────────────────── Tunable constants ───────────────────────────────
#
# A page with less than this many characters of extracted text is treated as
# either an image-heavy page (figure plate) or a poorly extracted scan. Set
# to 500 because:
#   * Empty pages of textbooks return ~0-50 chars (page numbers, headers).
#   * A typical paragraph contains 250-400 chars; a full text page 1500-3500.
#   * 500 chars cleanly excludes pure-image / mostly-empty pages.
PDF_TEXT_LAYER_MIN_CHARS_PER_PAGE: int = 500

# Fraction of sampled pages that must pass the char threshold to classify
# the whole document as text-PDF. 0.8 ensures we tolerate a few cover /
# divider / appendix pages without flipping to scan-PDF needlessly.
PDF_TEXT_LAYER_MIN_PAGE_RATIO: float = 0.8

# Cap on how many pages we sample. 20 is enough to be confident statistically
# without paying the latency cost of scanning a full 1500-page book just for
# classification.
#
# **Sampling strategy: uniform-distributed, NOT first-N.** Original
# implementation sampled the first 20 pages, which biased textbooks toward
# SCAN-PDF classification — their front matter (cover, copyright,
# dedication, TOC) often has < 500 chars of extracted text even when the
# main content pages are dense text. Real-world incident 2026-05-25:
# Small Animal Internal Medicine (1500-page text-PDF) classified as
# SCAN-PDF because 10/20 first pages were front matter, projected
# ~3-6h OCR run when ~30 min text-PDF parse was correct.
#
# Fix: ``_uniform_sample_indices`` distributes the sample across the
# whole document (stride = total / sample_size). For 1500-page book →
# pages [0, 75, 150, ..., 1425] sampled. Content chapters always hit.
PDF_TYPE_SAMPLE_SIZE: int = 20


def _uniform_sample_indices(total: int, sample_size: int) -> list[int]:
    """Return ``min(total, sample_size)`` 0-based page indices spread
    uniformly across ``[0, total)``.

    Used by ``detect_pdf_type`` to avoid the front-matter bias documented
    in PDF_TYPE_SAMPLE_SIZE: textbooks have low-text cover/TOC pages at
    the start, so sampling only first-N misclassifies them as SCAN-PDF.

    Examples:
      * total=20, sample_size=20 → [0, 1, 2, ..., 19] (sample all)
      * total=10, sample_size=20 → [0, 1, ..., 9] (sample all; cap)
      * total=100, sample_size=20 → [0, 5, 10, ..., 95]
      * total=1500, sample_size=20 → [0, 75, 150, ..., 1425]
    """
    if total <= 0 or sample_size <= 0:
        return []
    if total <= sample_size:
        return list(range(total))
    # Stride is float so the last index lands near total-1 without
    # overshooting (int() truncates).
    stride = total / sample_size
    return [int(i * stride) for i in range(sample_size)]


PdfType = Literal["text", "scan"]


@dataclass(frozen=True)
class PdfTypeDetection:
    """Return shape for ``detect_pdf_type``.

    All fields JSON-serialisable so callers can persist verbatim into
    ``documents.parse_ocr_used`` + ``documents.parse_ocr_detection_reason``.
    """
    pdf_type: PdfType
    do_ocr: bool  # convenience flag matching Docling's parameter naming
    reason: str
    pages_total: int
    pages_sampled: int
    pages_with_text: int


def detect_pdf_type(pdf_path: Path | str) -> PdfTypeDetection:
    """Classify a PDF as text-layer (text-PDF) or image-only (scan-PDF).

    Strategy:
      1. Open via ``pypdf.PdfReader``.
      2. Sample up to ``PDF_TYPE_SAMPLE_SIZE`` pages from the start.
      3. Count how many have ``>= PDF_TEXT_LAYER_MIN_CHARS_PER_PAGE`` chars.
      4. If ratio ``>= PDF_TEXT_LAYER_MIN_PAGE_RATIO`` → "text".
      5. Else → "scan".
      6. On any pypdf exception → "scan" with reason carrying the error.

    Pure function — never mutates state, never logs at higher than INFO.
    """
    path = Path(pdf_path)
    try:
        reader = pypdf.PdfReader(str(path))
    except Exception as exc:  # noqa: BLE001 — defensive: untrusted PDF
        reason = (
            f"pypdf failed to open PDF ({type(exc).__name__}: {str(exc)[:120]}) "
            f"— fallback to SCAN-PDF (do_ocr=True)"
        )
        logger.warning("detect_pdf_type: %s for %s", reason, path)
        return PdfTypeDetection(
            pdf_type="scan",
            do_ocr=True,
            reason=reason,
            pages_total=0,
            pages_sampled=0,
            pages_with_text=0,
        )

    total = len(reader.pages)
    sample_indices = _uniform_sample_indices(total, PDF_TYPE_SAMPLE_SIZE)
    sample_size = len(sample_indices)
    if sample_size == 0:
        reason = "PDF has 0 pages — fallback to SCAN-PDF (do_ocr=True)"
        return PdfTypeDetection(
            pdf_type="scan",
            do_ocr=True,
            reason=reason,
            pages_total=0,
            pages_sampled=0,
            pages_with_text=0,
        )

    pages_with_text = 0
    extraction_failures = 0
    for i in sample_indices:
        try:
            text = reader.pages[i].extract_text() or ""
        except Exception as exc:  # noqa: BLE001 — best-effort per-page
            extraction_failures += 1
            logger.debug(
                "detect_pdf_type: page %d extract_text failed: %s", i, exc,
            )
            continue
        if len(text) >= PDF_TEXT_LAYER_MIN_CHARS_PER_PAGE:
            pages_with_text += 1

    ratio = pages_with_text / sample_size if sample_size > 0 else 0.0

    if ratio >= PDF_TEXT_LAYER_MIN_PAGE_RATIO:
        reason = (
            f"{pages_with_text}/{sample_size} sampled pages have "
            f"≥{PDF_TEXT_LAYER_MIN_CHARS_PER_PAGE} chars text "
            f"(ratio {ratio:.0%} ≥ {PDF_TEXT_LAYER_MIN_PAGE_RATIO:.0%}) "
            f"— TEXT-PDF, OCR skipped"
        )
        return PdfTypeDetection(
            pdf_type="text",
            do_ocr=False,
            reason=reason,
            pages_total=total,
            pages_sampled=sample_size,
            pages_with_text=pages_with_text,
        )

    reason = (
        f"{pages_with_text}/{sample_size} sampled pages have "
        f"≥{PDF_TEXT_LAYER_MIN_CHARS_PER_PAGE} chars text "
        f"(ratio {ratio:.0%} < {PDF_TEXT_LAYER_MIN_PAGE_RATIO:.0%}) "
        f"— SCAN-PDF, OCR applied"
    )
    if extraction_failures:
        reason += f"; {extraction_failures} pages raised during extraction"
    return PdfTypeDetection(
        pdf_type="scan",
        do_ocr=True,
        reason=reason,
        pages_total=total,
        pages_sampled=sample_size,
        pages_with_text=pages_with_text,
    )
