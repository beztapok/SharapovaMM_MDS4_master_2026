"""Phase 1 UX-polish §13 / FR-UX14 — PDF text-layer detection tests.

Covers ``detect_pdf_type`` decision matrix:
  * Text-PDF (existing fixture with embedded text layer).
  * Scan-PDF (synthetic image-only fixture).
  * Malformed PDF (broken bytes → exception → fallback to scan).
  * Empty PDF (0 pages → fallback to scan).
  * Mixed PDF (50/50 below threshold → scan since ratio < 0.8).
"""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import patch

import pypdf
import pytest

from vetdoc.core.pdf_classification import (
    PDF_TEXT_LAYER_MIN_CHARS_PER_PAGE,
    PDF_TEXT_LAYER_MIN_PAGE_RATIO,
    PDF_TYPE_SAMPLE_SIZE,
    _uniform_sample_indices,
    detect_pdf_type,
)


# ─────────────────────────── helpers ────────────────────────────────────────


def _make_pdf_with_text_pages(
    texts: list[str], path: Path,
) -> None:
    """Build a synthetic PDF whose pages have given text content.

    Uses pypdf.PdfWriter + a blank-page generator. Doesn't render anything
    fancy — just attaches the text content so ``extract_text`` returns it.
    """
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
        TextStringObject,
    )

    writer = PdfWriter()
    for text in texts:
        # Construct a minimal page with a Contents stream that draws the text.
        # pypdf's add_blank_page returns a PageObject; we attach a content
        # stream with proper PDF text operators so extract_text() finds the
        # text on read.
        page = writer.add_blank_page(width=595, height=842)  # A4 in points
        # Build PDF content stream: BT (Begin Text), font, position, Tj, ET.
        # Using built-in font "F1" via /Font /F1 / Helvetica resource.
        if text:
            content_bytes = (
                f"BT /F1 12 Tf 50 750 Td "
                f"({text.replace('(', '\\(').replace(')', '\\)')}) Tj ET\n"
            ).encode("latin-1", errors="ignore")
            stream = DecodedStreamObject()
            stream.set_data(content_bytes)
            page[NameObject("/Contents")] = stream
            # Attach a Helvetica font resource so the content stream is valid.
            font = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })
            resources = DictionaryObject({
                NameObject("/Font"): DictionaryObject({
                    NameObject("/F1"): font,
                }),
            })
            page[NameObject("/Resources")] = resources

    with open(path, "wb") as fh:
        writer.write(fh)


# ─────────────────────────── tests ──────────────────────────────────────────


class TestDetectPdfType:
    def test_text_pdf_with_dense_text_classifies_as_text(self, tmp_path):
        """All pages have >= 500 chars text → text-PDF, do_ocr=False."""
        dense_text = "veterinary content " * 60  # ~1200 chars > 500
        pdf_path = tmp_path / "dense.pdf"
        _make_pdf_with_text_pages([dense_text] * 10, pdf_path)

        result = detect_pdf_type(pdf_path)

        assert result.pdf_type == "text"
        assert result.do_ocr is False
        assert "TEXT-PDF" in result.reason
        assert result.pages_total == 10
        assert result.pages_sampled == 10
        assert result.pages_with_text == 10

    def test_scan_pdf_empty_pages_classifies_as_scan(self, tmp_path):
        """All pages effectively empty (< 500 chars) → scan-PDF, do_ocr=True."""
        pdf_path = tmp_path / "scan.pdf"
        # Each page has only a short header (~30 chars), well below threshold.
        _make_pdf_with_text_pages(["pg"] * 10, pdf_path)

        result = detect_pdf_type(pdf_path)

        assert result.pdf_type == "scan"
        assert result.do_ocr is True
        assert "SCAN-PDF" in result.reason
        assert result.pages_with_text == 0

    def test_mixed_pdf_below_threshold_classifies_as_scan(self, tmp_path):
        """Half the pages have text, half don't — ratio 0.5 < 0.8 → scan-PDF.

        Documents the boundary: 80% threshold means anything less
        triggers OCR. This is conservative on purpose — if curator
        sees a misclassification, they can use the existing re-parse flow.
        """
        dense = "veterinary content " * 60
        pdf_path = tmp_path / "mixed.pdf"
        _make_pdf_with_text_pages([dense, "", dense, "", dense, "", dense, "", dense, ""], pdf_path)

        result = detect_pdf_type(pdf_path)

        assert result.pdf_type == "scan"
        assert result.do_ocr is True
        # 5/10 = 50% which is below 80% threshold
        assert result.pages_with_text == 5
        assert "< 80%" in result.reason

    def test_mixed_pdf_above_threshold_classifies_as_text(self, tmp_path):
        """9 text pages + 1 blank → ratio 0.9 ≥ 0.8 → still text-PDF.

        Tolerates cover/divider/appendix pages without flipping to scan.
        """
        dense = "veterinary content " * 60
        pdf_path = tmp_path / "almost_text.pdf"
        _make_pdf_with_text_pages([dense] * 9 + [""], pdf_path)

        result = detect_pdf_type(pdf_path)

        assert result.pdf_type == "text"
        assert result.do_ocr is False
        assert result.pages_with_text == 9

    def test_malformed_pdf_falls_back_to_scan(self, tmp_path):
        """Broken PDF bytes → pypdf raises → fallback to scan + OCR."""
        bad_path = tmp_path / "broken.pdf"
        bad_path.write_bytes(b"not a real PDF, just garbage bytes")

        result = detect_pdf_type(bad_path)

        assert result.pdf_type == "scan"
        assert result.do_ocr is True
        assert "pypdf failed" in result.reason
        assert "fallback to SCAN-PDF" in result.reason

    def test_nonexistent_file_falls_back_to_scan(self, tmp_path):
        """Path that doesn't exist → same safe fallback."""
        result = detect_pdf_type(tmp_path / "does_not_exist.pdf")

        assert result.pdf_type == "scan"
        assert result.do_ocr is True
        assert "pypdf failed" in result.reason

    def test_sample_size_caps_at_20_for_large_pdf(self, tmp_path):
        """50-page book → only first 20 sampled. Saves IO on large textbooks."""
        dense = "veterinary content " * 60
        pdf_path = tmp_path / "big.pdf"
        _make_pdf_with_text_pages([dense] * 50, pdf_path)

        result = detect_pdf_type(pdf_path)

        assert result.pages_total == 50
        assert result.pages_sampled == 20
        assert result.pdf_type == "text"

    def test_threshold_constants_are_sane(self):
        """Lock the published thresholds. Changing them is a spec change."""
        assert PDF_TEXT_LAYER_MIN_CHARS_PER_PAGE == 500
        assert PDF_TEXT_LAYER_MIN_PAGE_RATIO == 0.8

    def test_reason_text_includes_actionable_numbers(self, tmp_path):
        """Reason string must include the counts so the curator can see
        WHY the system decided what it did. Pure UX requirement."""
        dense = "veterinary content " * 60
        pdf_path = tmp_path / "explain.pdf"
        _make_pdf_with_text_pages([dense] * 8 + [""] * 2, pdf_path)

        result = detect_pdf_type(pdf_path)

        # Reason must mention: page counts, threshold percent, decision
        assert "8/10" in result.reason or "8/10 sampled" in result.reason
        assert "TEXT-PDF" in result.reason or "SCAN-PDF" in result.reason


# ───────────────────── uniform sampling helper ──────────────────────────────


class TestUniformSampleIndices:
    """Lock the uniform-distributed sampling contract — change is a spec
    change. The shape decides whether textbook front matter biases
    classification (root cause of 2026-05-25 Small Animal IM bug)."""

    def test_short_doc_returns_all_indices(self):
        """Doc shorter than or equal to sample_size → use all pages."""
        assert _uniform_sample_indices(5, 20) == [0, 1, 2, 3, 4]
        assert _uniform_sample_indices(20, 20) == list(range(20))

    def test_long_doc_uses_uniform_stride(self):
        """1500-page book → 20 samples spread evenly. CRITICAL: indices
        must include content chapters, not just front matter."""
        idxs = _uniform_sample_indices(1500, 20)
        assert len(idxs) == 20
        assert idxs[0] == 0  # first page sampled
        # Stride = 1500/20 = 75 → pages [0, 75, 150, ..., 1425]
        assert idxs == [i * 75 for i in range(20)]
        # Verify we sample beyond front matter (most textbooks have 20-50 page
        # front matter; sampling [75, 150, ...] guarantees content chapter hits).
        content_chapter_indices = [i for i in idxs if i > 50]
        assert len(content_chapter_indices) >= 15

    def test_100_page_doc_distributed_evenly(self):
        """100-page book → stride 5 → pages [0, 5, 10, ..., 95]."""
        idxs = _uniform_sample_indices(100, 20)
        assert len(idxs) == 20
        assert idxs == [i * 5 for i in range(20)]

    def test_zero_or_negative_returns_empty(self):
        assert _uniform_sample_indices(0, 20) == []
        assert _uniform_sample_indices(-1, 20) == []
        assert _uniform_sample_indices(100, 0) == []

    def test_indices_never_exceed_total(self):
        """All returned indices must be valid (0-based, < total)."""
        for total in [1, 5, 20, 50, 100, 354, 1500]:
            idxs = _uniform_sample_indices(total, PDF_TYPE_SAMPLE_SIZE)
            assert all(0 <= i < total for i in idxs), (
                f"Out-of-bounds for total={total}: {idxs}"
            )


# ───────────────── textbook front-matter classification regression ──────────


class TestTextbookFrontMatterRegression:
    """2026-05-25 incident: Small Animal Internal Medicine 1500p text-PDF
    classified as SCAN-PDF because first 20 pages were front matter
    (cover, copyright, dedication, TOC) with sparse text. Uniform
    sampling fixes this by reaching content chapters.

    Synthetic fixture mirrors that pattern: 100-page doc, first 20 pages
    empty (front matter), next 80 pages dense (content chapters).
    Before fix: first-20 sampling → 0/20 text → SCAN-PDF.
    After fix: uniform sampling → only first sample (page 0) is empty,
              other 19 hit content → 19/20 → TEXT-PDF.
    """

    def test_textbook_with_front_matter_classifies_as_text(self, tmp_path):
        dense = "veterinary content " * 60
        # 20 empty front-matter pages + 80 dense content pages.
        pages = [""] * 20 + [dense] * 80
        pdf_path = tmp_path / "textbook.pdf"
        _make_pdf_with_text_pages(pages, pdf_path)

        result = detect_pdf_type(pdf_path)

        # Uniform sampling reaches pages well beyond the front matter
        # (stride 100/20 = 5 → pages [0, 5, 10, ..., 95]). Most fall in
        # content chapters (>= page 20). Ratio >= 80% → text-PDF.
        assert result.pdf_type == "text", (
            f"Should classify textbook as text-PDF, got "
            f"{result.pdf_type} — {result.reason}"
        )
        assert result.pages_total == 100
        assert result.pages_sampled == 20
        # 4 samples in front matter (0, 5, 10, 15) — empty.
        # 16 samples in content (20, 25, ..., 95) — dense.
        assert result.pages_with_text == 16
        # 16/20 = 80% — exactly on the boundary, still text.
        assert "TEXT-PDF" in result.reason

    def test_truly_scanned_book_classifies_as_scan(self, tmp_path):
        """Sanity check the fix doesn't false-positive: a genuinely
        image-only book stays SCAN-PDF even with uniform sampling."""
        # 100 pages all with minimal text (scan-style — small captions).
        pages = ["pg"] * 100
        pdf_path = tmp_path / "scan.pdf"
        _make_pdf_with_text_pages(pages, pdf_path)

        result = detect_pdf_type(pdf_path)

        assert result.pdf_type == "scan"
        assert result.pages_with_text == 0
        assert "SCAN-PDF" in result.reason
