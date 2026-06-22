"""Automatic QA checks per plan §5.6.

Per-page checks run for every page right after parsing. Their outputs are
persisted to parse_pages.{status, warnings} and surfaced in the Parse Review
UI so the developer reviews only the pages that actually need attention.

Document-level checks run once after all pages are parsed and feed
parse_reports.checks (a snapshot — manual review does not mutate them).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from vetdoc.infrastructure.parsers.docling_parser import ParsedElement


class CheckSeverity(StrEnum):
    OK = "ok"
    WARNING = "warning"
    ERROR = "error"


@dataclass
class PageCheckResult:
    check_id: str
    severity: CheckSeverity
    detail: str


# ── Per-page checks ───────────────────────────────────────────────────────

def check_page_not_empty(text_length: int, page_number: int) -> PageCheckResult:
    """Empty pages are usually scan glitches or copy-protected pages."""
    if text_length == 0:
        return PageCheckResult(
            "EMPTY_PAGE", CheckSeverity.ERROR,
            f"Page {page_number}: 0 characters extracted",
        )
    if text_length < 50:
        return PageCheckResult(
            "VERY_SHORT_PAGE", CheckSeverity.WARNING,
            f"Page {page_number}: only {text_length} chars (possible cover/divider)",
        )
    return PageCheckResult(
        "PAGE_NOT_EMPTY", CheckSeverity.OK, f"{text_length} chars",
    )


def check_ocr_confidence(
    ocr_used: bool, ocr_confidence: float | None
) -> PageCheckResult:
    """OCR confidence below 70% is essentially guessing — unsafe for medical text."""
    if not ocr_used:
        return PageCheckResult(
            "OCR_NOT_USED", CheckSeverity.OK, "Digital text, no OCR needed",
        )
    if ocr_confidence is None:
        return PageCheckResult(
            "OCR_NO_CONFIDENCE", CheckSeverity.WARNING,
            "OCR used but confidence not reported",
        )
    if ocr_confidence < 0.70:
        return PageCheckResult(
            "OCR_LOW_CONFIDENCE", CheckSeverity.ERROR,
            f"OCR confidence {ocr_confidence:.0%} — too low for medical text",
        )
    if ocr_confidence < 0.85:
        return PageCheckResult(
            "OCR_MEDIUM_CONFIDENCE", CheckSeverity.WARNING,
            f"OCR confidence {ocr_confidence:.0%} — review recommended",
        )
    return PageCheckResult(
        "OCR_CONFIDENCE_OK", CheckSeverity.OK,
        f"OCR confidence {ocr_confidence:.0%}",
    )


# Mojibake markers that appear when UTF-8 bytes are decoded as latin-1 and the
# resulting string is then re-encoded as UTF-8. Specifically: Cyrillic
# letters (which are 2 bytes in UTF-8 starting with 0xD0/0xD1) become "Ð"/"Ñ".
_MOJIBAKE_CHARS = ("Ð", "Ñ", "Ã", "Â")


def check_cyrillic_encoding(text: str, document_language: str) -> PageCheckResult:
    """Detect mojibake on Ukrainian / mixed documents.

    For pure EN documents this is a no-op. For UK/mixed: count "Ð"/"Ñ"-style
    markers and the Cyrillic ratio. Reject pages with >10 mojibake characters
    outright (parsing went wrong); warn when there's no Cyrillic at all in a
    UK document larger than 100 chars (could be an English subsection or an
    encoding bug — the reviewer decides).
    """
    if document_language not in ("uk", "mixed"):
        return PageCheckResult(
            "ENCODING_NA", CheckSeverity.OK, "Non-Cyrillic document",
        )
    if not text:
        return PageCheckResult(
            "ENCODING_EMPTY", CheckSeverity.OK, "Empty page, encoding check skipped",
        )

    mojibake_count = sum(text.count(c) for c in _MOJIBAKE_CHARS)
    if mojibake_count > 10:
        return PageCheckResult(
            "ENCODING_MOJIBAKE", CheckSeverity.ERROR,
            f"Detected {mojibake_count} mojibake characters (Ð/Ñ/Ã/Â) — likely encoding error",
        )

    cyrillic_count = sum(1 for c in text if "Ѐ" <= c <= "ӿ")
    ratio = cyrillic_count / len(text)
    if ratio < 0.05 and len(text) > 100:
        return PageCheckResult(
            "ENCODING_NO_CYRILLIC", CheckSeverity.WARNING,
            f"Only {ratio:.1%} Cyrillic in UK doc — may be EN section or encoding issue",
        )

    return PageCheckResult(
        "ENCODING_OK", CheckSeverity.OK, f"{ratio:.0%} Cyrillic characters",
    )


def check_table_structure(elements: list[ParsedElement]) -> PageCheckResult:
    """Tables with <2 rows or <2 cols indicate Docling collapsed structure.
    Critical for dosage tables — a 1×N table loses the species-vs-dose mapping.
    """
    tables = [e for e in elements if e.type == "table"]
    if not tables:
        return PageCheckResult(
            "TABLE_NA", CheckSeverity.OK, "No tables on this page",
        )

    suspicious: list[str] = []
    for i, t in enumerate(tables):
        rows = t.rows or 0
        cols = t.cols or 0
        if rows < 2 or cols < 2:
            suspicious.append(f"#{i + 1}: {rows}×{cols}")

    if suspicious:
        return PageCheckResult(
            "TABLE_SUSPICIOUS", CheckSeverity.WARNING,
            f"Suspicious table structure: {'; '.join(suspicious)}",
        )

    return PageCheckResult(
        "TABLE_OK", CheckSeverity.OK,
        f"{len(tables)} tables with valid structure",
    )


# ── Aggregator ────────────────────────────────────────────────────────────

def run_page_checks(
    *,
    page_number: int,
    text: str,
    ocr_used: bool,
    ocr_confidence: float | None,
    elements: list[ParsedElement],
    document_language: str,
) -> tuple[str, list[str]]:
    """Run all per-page checks and aggregate to (status, warning_codes).

    Status = "error" if any ERROR; else "warning" if any WARNING; else "ok".
    """
    results = [
        check_page_not_empty(len(text), page_number),
        check_ocr_confidence(ocr_used, ocr_confidence),
        check_cyrillic_encoding(text, document_language),
        check_table_structure(elements),
    ]

    warnings = [r.check_id for r in results if r.severity != CheckSeverity.OK]

    if any(r.severity == CheckSeverity.ERROR for r in results):
        return "error", warnings
    if any(r.severity == CheckSeverity.WARNING for r in results):
        return "warning", warnings
    return "ok", []


# ── Document-level checks ─────────────────────────────────────────────────

def run_document_checks(
    *,
    pdf_page_count: int,
    parsed_page_count: int,
    all_elements: list[ParsedElement],
    document_language: str,
) -> dict[str, dict]:
    """Run document-wide checks; return dict for parse_reports.checks (jsonb)."""
    checks: dict[str, dict] = {}

    # 1. Page count match — a mismatch suggests Docling skipped pages.
    if pdf_page_count == parsed_page_count:
        checks["page_count_match"] = {
            "status": "ok",
            "detail": f"{parsed_page_count}/{pdf_page_count} pages parsed",
        }
    else:
        checks["page_count_match"] = {
            "status": "error",
            "detail": f"PDF has {pdf_page_count} pages but only {parsed_page_count} parsed",
        }

    # 2. Heading hierarchy — H1 → H3 jumps signal mis-detected structure.
    headings = [e for e in all_elements if e.type == "heading"]
    levels = [e.level or 0 for e in headings]
    jumps: list[str] = []
    for i in range(1, len(levels)):
        if levels[i] - levels[i - 1] > 1:
            jumps.append(f"H{levels[i - 1]}→H{levels[i]}")
    checks["heading_hierarchy"] = (
        {"status": "warning", "detail": f"Level jumps: {', '.join(jumps[:5])}"}
        if jumps
        else {"status": "ok", "detail": "No level jumps"}
    )

    # 3. Tables found
    tables = [e for e in all_elements if e.type == "table"]
    bad = [t for t in tables if (t.rows or 0) < 2 or (t.cols or 0) < 2]
    if not tables:
        checks["tables_found"] = {"status": "info", "detail": "No tables in document"}
    elif bad:
        checks["tables_found"] = {
            "status": "warning",
            "detail": f"{len(bad)}/{len(tables)} tables with suspicious structure",
        }
    else:
        checks["tables_found"] = {
            "status": "ok",
            "detail": f"{len(tables)} tables with valid structure",
        }

    # 4. Encoding summary (UK / mixed only)
    if document_language in ("uk", "mixed"):
        text_blob = "".join(e.text for e in all_elements if e.text)
        if text_blob:
            cyrillic_count = sum(1 for c in text_blob if "Ѐ" <= c <= "ӿ")
            ratio = cyrillic_count / len(text_blob)
            checks["encoding_valid"] = {
                "status": "ok" if ratio > 0.10 else "warning",
                "detail": f"{ratio:.1%} Cyrillic across all parsed text",
            }
        else:
            checks["encoding_valid"] = {"status": "info", "detail": "Empty document"}

    return checks


def summarize_elements(all_elements: list[ParsedElement]) -> dict[str, object]:
    """Aggregate per-element counts for parse_reports.elements_summary."""
    by_type: dict[str, int] = {}
    by_heading_level: dict[str, int] = {}
    for e in all_elements:
        by_type[e.type] = by_type.get(e.type, 0) + 1
        if e.type == "heading" and e.level:
            key = f"h{e.level}"
            by_heading_level[key] = by_heading_level.get(key, 0) + 1

    summary: dict[str, object] = {
        "paragraphs": by_type.get("paragraph", 0),
        "tables": by_type.get("table", 0),
        "images": by_type.get("image_caption", 0),
        "lists": by_type.get("list", 0),
        "headings": by_heading_level,
    }
    return summary


def count_elements(elements: list[ParsedElement]) -> dict[str, int]:
    """Per-page element counts for parse_pages.elements_count."""
    counts: dict[str, int] = {}
    for e in elements:
        counts[e.type] = counts.get(e.type, 0) + 1
    return counts
