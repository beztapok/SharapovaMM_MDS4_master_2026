"""Rule-based content-role classifier.

Runs synchronously inside parse_pdf right after Docling, before per-page QA
checks. Pure Python — no I/O, no LLM, no model load. Adds a `content_role`
to every parsed element. Chunker downstream uses this to skip META content
(References, Acknowledgements, headers/footers, watermarks, ...).

Design choices:
  • Order matters: specific rules win over general fallbacks. Tables are
    always informational; an explicit Docling header/footer label trumps
    any text-pattern guess.
  • A "section heading" matches a META section name (e.g. "References") and
    casts every following element on the page into that role until a NEW
    informational heading shows up. Cross-page sticky-section is handled by
    the orchestrator.
  • Repeated short lines (3+ pages) are collected once per document and
    treated as headers/footers — Docling does not always tag these.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from vetdoc.domain.content_role import ContentRole

# ── Regex patterns ────────────────────────────────────────────────────────

# Page-level repetition signals — copyright lines, journal banners, page #s.
_HEADER_FOOTER_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in (
        r"©\s*\d{4}",
        r"\bAll rights reserved\b",
        r"\bISSN\s*[\d-]+\b",
        r"\bVolume\s+\d+.*\bIssue\s+\d+",
        r"^\s*\d+\s*$",                            # standalone page number
        r"^\s*[Pp](?:age)?\s*\d+\s*$",
        r"^\s*\d+\s+of\s+\d+\s*$",
    )
]

# Wiley/Elsevier-style download/license watermarks. These tend to bleed into
# the body text when Docling unwraps a sidebar margin note.
_WATERMARK_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in (
        r"Downloaded from https?://",
        r"\bWiley\s+Online\s+Library\b",
        r"\d{8},\s*\d+,\s*Downloaded from",
        r"OA articles are governed by",
        r"\brules of use\b",
    )
]

# Inline patterns — single-paragraph signals that don't need a section heading.
_INLINE_PATTERNS: dict[str, list[re.Pattern]] = {
    ContentRole.LEGAL.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"\bSee the Terms and Conditions\b",
            r"\bCreative Commons( License)?\b",
            r"\bThis article is protected by copyright\b",
            r"\bReproduction in any form\b",
            r"\bAll rights reserved\b",
            # ISBN line — alone on a paragraph or with bracket noise.
            # 10- or 13-digit form, hyphens optional, X allowed as checksum.
            r"^\s*ISBN[:\s\-]*[\d\-Xx]+\s*$",
            # Copyright lines: © ESCCAP 2006-2021, (c) 2024, Copyright 2020.
            # Two patterns: symbol forms (© / (c)) just need a space after;
            # the word "Copyright" uses \b so we don't match copyrightable etc.
            r"^\s*(©|\(c\))\s+.*?\d{4}",
            r"^\s*Copyright\b.*?\d{4}",
            # Publication info: "First Edition Published by X in December 2006",
            # "Published by Wiley", "Published in 2024"
            r"^\s*(First|Second|Third|\d+(st|nd|rd|th))\s+Edition\b.*\bPublished\b",
            r"^\s*Published\s+(by|in)\b.*$",
        )
    ],
    # Cover-page fragments — short ALL-CAPS multi-word text Docling extracts
    # from stylized cover/title pages. Tight pattern to avoid catching
    # scientific binomials (TOXOCARA CANIS) or short abbreviations (BSAVA,
    # FeLV — actually mixed case so wouldn't match).
    #
    # Constraints chosen experimentally on ESCCAP cover (worm control doc):
    # - 3+ ALL-CAPS words (catches "COMPANION ANIMAL PARASITES", skips
    #   2-word species binomials)
    # - each word 4+ chars (filters initialisms)
    # - total length 12-80 chars (skips single-word and full sentences)
    # Best-effort; cover-page detection truly needs page-aware logic (pages
    # 1-3 are almost always cover). Recorded as backlog item.
    ContentRole.COVER_PAGE.value: [
        re.compile(p) for p in (
            # 3+ ALL CAPS words, each 4+ chars, no digits, no punctuation
            r"^\s*[A-Z]{4,}(\s+[A-Z]{4,}){2,5}\s*$",
        )
    ],
    ContentRole.AUTHOR_INFO.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"^\s*[*†‡§]\s*(Formerly|College|Department|School|University|Hospital|Faculty)",
            r"\bCorresponding author.*email\b",
            r"\bORCID\b.*\d{4}-\d{4}",
            r"^[*†‡§]\d*Department\b",
        )
    ],
    ContentRole.SUBMISSION_INFO.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"Submission received:.*Revised:.*Accepted:",
            r"\bReceived:?\s+\d{1,2}\s+\w+\s+\d{4}",
            r"Accepted:?\s+\d{1,2}\s+\w+\s+\d{4}",
            r"\bhttps?://doi\.org/\d+\.\d+/",
        )
    ],
    # Section labels — APPENDIX / CHAPTER / SECTION / PART that Docling
    # mislabeled as `text` instead of `section_header`. These are pure
    # navigation labels (no content) so we route them to META; the chunker
    # then skips them via is_informational(role)=False. The properly-labeled
    # headings are already skipped at the `type=="heading"` check in the
    # chunker; this catches the mis-labels.
    ContentRole.HEADER_FOOTER.value: [
        re.compile(p, re.IGNORECASE) for p in (
            # APPENDIX 1, APPENDIX 1 - GLOSSARY, APPENDIX I
            r"^\s*APPENDIX\s+[\dIVX]+([\s\-:]+.+)?\s*$",
            # CHAPTER 5, CHAPTER 5: Pharmacology
            r"^\s*CHAPTER\s+\d+([\s\-:]+.+)?\s*$",
            # SECTION 2.3, SECTION 2.3.1 - Subsection
            r"^\s*SECTION\s+\d+(\.\d+)*([\s\-:]+.+)?\s*$",
            # PART I, PART 1
            r"^\s*PART\s+[\dIVX]+([\s\-:]+.+)?\s*$",
            # Ukrainian
            r"^\s*ДОДАТОК\s+\d+([\s\-:]+.+)?\s*$",
            r"^\s*РОЗДІЛ\s+\d+([\s\-:]+.+)?\s*$",
            # Russian
            r"^\s*ПРИЛОЖЕНИЕ\s+\d+([\s\-:]+.+)?\s*$",
            r"^\s*ГЛАВА\s+\d+([\s\-:]+.+)?\s*$",
        )
    ],
    # Cross-references — sentences whose ONLY job is to point at another part of
    # the book ("see Tables 2A and 3-7"). They mention real entities so vector
    # search will find them, but the actual content is elsewhere. In print
    # they're navigation; in RAG they're noise that wastes a top-K slot and
    # tempts the LLM to either echo "see Tables X" or hallucinate. We classify
    # them as META so the chunker skips them.
    #
    # Heuristic: match the whole sentence-like fragment that starts with a
    # cross-reference verb AND ends with a Table/Figure/Chapter/etc anchor.
    # Avoids over-matching real body text that just mentions a Figure number
    # in passing (e.g. "Figure 5 below shows ...") — those don't start with
    # see/refer/for further information.
    ContentRole.CROSS_REFERENCE.value: [
        re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
            # "For further/more information on X see Tables/Figures Y..."
            r"^\s*[Ff]or\s+(further|more|additional|detailed)\s+(information|details?|reading)\b.*?\b(see|refer to|consult)\b.*?\b(Tables?|Figures?|Chapters?|Sections?|Appendix|Appendices)\b.*?[.;]?\s*$",
            # Standalone "See Tables 2A and 3-7." / "See Figure 5."
            r"^\s*[Ss]ee\s+(Tables?|Figures?|Chapters?|Sections?|Appendix|Appendices)\s+[\w\d,\-\sand]+[.;]?\s*$",
            # "Refer to Chapter 5 for ..."
            r"^\s*[Rr]efer\s+to\s+(Tables?|Figures?|Chapters?|Sections?|Appendix|Appendices)\s+[\w\d,\-\sand]+\b.*?[.;]?\s*$",
            # "As (shown|described|discussed) in Table X ..."
            r"^\s*[Aa]s\s+(shown|described|discussed|outlined|summari[sz]ed)\s+in\s+(Tables?|Figures?|Chapters?|Sections?)\s+[\w\d,\-\sand]+[.;]?\s*$",
            # "(See Table 5)" / "(Figure 3)" — parenthetical-only paragraphs
            r"^\s*\(\s*[Ss]ee\s+(Tables?|Figures?|Chapters?|Sections?)\s+[\w\d,\-\sand]+\s*\)\s*$",
        )
    ],
}

# Section-heading patterns. When a heading matches, every subsequent element
# on the page (until a new informational heading) is tagged with that role.
_SECTION_HEADING_PATTERNS: dict[str, list[re.Pattern]] = {
    ContentRole.REFERENCES.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"^\s*References?\s*$",
            r"^\s*Bibliography\s*$",
            r"^\s*Literature\s+Cited\s*$",
            r"^\s*Список\s+літератури\s*$",
            r"^\s*Література\s*$",
            r"^\s*Джерела\s*$",
        )
    ],
    ContentRole.ACKNOWLEDGEMENTS.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"^\s*Acknowledg[e]?ments?\s*$",
            r"^\s*Подяки?\s*$",
            r"^\s*Вдячності?\s*$",
        )
    ],
    ContentRole.AUTHOR_INFO.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"^\s*Author\s+[Ii]nformation\s*$",
            r"^\s*Authors?\s*$",
            r"^\s*Affiliations?\s*$",
            r"^\s*Відомості\s+про\s+авторів\s*$",
        )
    ],
    ContentRole.CONFLICT_OF_INTEREST.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"^\s*Conflict[s]?\s+of\s+[Ii]nterest[s]?\s*$",
            r"^\s*Competing\s+[Ii]nterests?\s*$",
            r"^\s*Declaration[s]?\s+of\s+[Ii]nterest\s*$",
            r"^\s*Конфлікт\s+інтересів\s*$",
        )
    ],
    ContentRole.AUTHOR_CONTRIBUTIONS.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"^\s*Author\s+[Cc]ontributions?\s*$",
            r"^\s*Внесок\s+авторів\s*$",
            r"^\s*CRediT\s+",
        )
    ],
    ContentRole.ABBREVIATIONS.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"^\s*Abbreviations?\s*$",
            r"^\s*List\s+of\s+[Aa]bbreviations?\s*$",
            r"^\s*Скорочення\s*$",
            r"^\s*Список\s+скорочень\s*$",
            r"^\s*Абревіатури\s*$",
        )
    ],
    ContentRole.TOC.value: [
        re.compile(p, re.IGNORECASE) for p in (
            r"^\s*Contents?\s*$",
            r"^\s*Table\s+of\s+[Cc]ontents?\s*$",
            r"^\s*Зміст\s*$",
            # "List of Tables/Figures" sections (and their UA/RU equivalents).
            # Content under these headings is navigation, not RAG-useful body.
            r"^\s*List\s+of\s+(Tables?|Figures?)\s*$",
            r"^\s*Tables?\s*$",
            r"^\s*Figures?\s*$",
            r"^\s*ТАБЛИЦІ\s*$",
            r"^\s*РИСУНКИ\s*$",
            r"^\s*Список\s+(ілюстрацій|таблиць|рисунків)\s*$",
            r"^\s*Перелік\s+(таблиць|рисунків|ілюстрацій)\s*$",
        )
    ],
}

# Lines that LOOK like TOC rows even outside a "Contents" heading
# (dotted leader, ellipsis, or wide gap before a trailing page number).
_TOC_LINE_PATTERN = re.compile(r"\.{3,}\s*\d+\s*$|…{2,}\s*\d+\s*$|\s{4,}\d+\s*$")

# Common paragraph keywords inside body that signal continuing META role.
# (e.g. "Funding:" inside Acknowledgements.)
_META_PARAGRAPH_PREFIXES = {
    ContentRole.CONFLICT_OF_INTEREST.value: re.compile(
        r"^\s*Conflict\s+of\s+[Ii]nterest\s*[:.]", re.IGNORECASE,
    ),
    ContentRole.AUTHOR_CONTRIBUTIONS.value: re.compile(
        r"^\s*Author\s+Contributions?\s*[:.]", re.IGNORECASE,
    ),
    ContentRole.ACKNOWLEDGEMENTS.value: re.compile(
        r"^\s*(Funding|Support)\s*[:.]", re.IGNORECASE,
    ),
}


# ── Public types ──────────────────────────────────────────────────────────

@dataclass
class ClassifiedElement:
    """Wraps a Docling element dict with the assigned role + audit data."""

    original: dict[str, Any]
    content_role: str            # ContentRole.value
    confidence: float            # 0.0 – 1.0
    reason: str                  # short human-readable explanation

    def as_jsonb_extra(self) -> dict[str, Any]:
        """Fields injected into the element dict before persistence."""
        return {
            "content_role": self.content_role,
            "content_role_confidence": round(self.confidence, 2),
            "content_role_reason": self.reason,
        }


# ── Classification ────────────────────────────────────────────────────────

def detect_repeated_headers(
    all_pages_elements: dict[int, list[dict]],
    *,
    min_pages: int = 3,
    min_len: int = 5,
    max_len: int = 150,
) -> set[str]:
    """Find lines that appear on `min_pages` or more — likely headers/footers
    that Docling did not tag explicitly. Whitespace-trimmed exact match.
    """
    counter: Counter[str] = Counter()
    for elements in all_pages_elements.values():
        # de-dupe within a page so a paragraph repeated by Docling on one page
        # doesn't inflate the count.
        on_page: set[str] = set()
        for elem in elements:
            text = (elem.get("text") or "").strip()
            if min_len < len(text) < max_len:
                on_page.add(text)
        for t in on_page:
            counter[t] += 1
    return {t for t, n in counter.items() if n >= min_pages}


def classify_page_elements(
    elements: list[dict],
    *,
    page_number: int,
    total_pages: int,
    document_language: str,
    repeated_headers: set[str] | None = None,
    sticky_section_role: str | None = None,
    page_table_markers: set[str] | None = None,
) -> tuple[list[ClassifiedElement], str | None]:
    """Classify every element on a single page.

    Returns (classified, sticky_role) — `sticky_role` is the META section
    role still active at end-of-page (None if the page ended with informational
    content). Caller threads this through page boundaries: if page 5 ends in
    the middle of References, page 6's first paragraph stays REFERENCES until
    a new informational heading shows up.
    """
    repeated = repeated_headers or set()
    out: list[ClassifiedElement] = []
    active = sticky_section_role  # may be inherited from previous page

    for elem in elements:
        text = (elem.get("text") or "").strip()
        elem_type = (elem.get("type") or "paragraph").lower()
        label = (elem.get("label") or "").lower()

        # 1. Empty element — purely structural, skip from chunks.
        # EXCEPT tables (Docling stores `text=""` on TableItem; the real
        # content lives in `data.table_cells`) and image_caption items
        # (caption may come from `caption_text` field, not `text`).
        # Skipping these as "empty" would silently drop dosage tables.
        if not text and elem_type not in ("table", "image_caption"):
            out.append(ClassifiedElement(elem, ContentRole.HEADER_FOOTER, 1.0, "empty"))
            continue

        # 2. Docling explicitly labeled it (page-header / page-footer / etc).
        if any(s in label for s in ("page_header", "page_footer", "page_number")):
            out.append(ClassifiedElement(
                elem, ContentRole.HEADER_FOOTER, 1.0, f"docling label: {label}",
            ))
            continue
        if elem_type in ("header", "footer", "page_number"):
            out.append(ClassifiedElement(
                elem, ContentRole.HEADER_FOOTER, 1.0, f"docling type: {elem_type}",
            ))
            continue

        # 2b. Docling tagged the item as a footnote ("* In specialised laboratories
        # only", "p.i. post infection"). The table renderer folds these inline
        # into the referencing cell — keeping the standalone item would either
        # leak a meaningless fragment as its own chunk or duplicate the
        # definition once unfolded. Either way, drop it from the chunk stream.
        if label == "footnote":
            out.append(ClassifiedElement(
                elem, ContentRole.FOOTNOTE, 1.0, "docling label: footnote",
            ))
            continue

        # 2c. Structural footnote detection (2026-05-24, extended for list_item
        # 2026-05-24 review): Docling sometimes leaves a marker-prefixed
        # footnote as label="text" OR label="list_item" — both routed to
        # elem_type∈{paragraph, list} by the caller. Real cases:
        #   • Ukrainian dermatology p.15: `* Ліпідонезалежні...` (paragraph).
        #   • ESCCAP TBE p.38 `#/texts/674`: `2 In dogs, there is no biphasic
        #     course as described in humans.` (list_item, etype=list).
        # Promote to FOOTNOTE iff:
        #   • the text structurally parses as a footnote (`* def`, `** def`,
        #     `† def`, glossary `p.i. expansion`, digit `1 def ...`), AND
        #   • the parsed marker is actually used as an anchor in some table
        #     cell on this page.
        # The two-sided coupling avoids false positives — a body paragraph
        # that starts with `*` as a stylistic choice won't be promoted if no
        # table cell uses the same `*`.
        if elem_type in ("paragraph", "list") and page_table_markers:
            from .table_render import parse_footnote
            parsed_fn = parse_footnote(text)
            if parsed_fn and parsed_fn[0] in page_table_markers:
                out.append(ClassifiedElement(
                    elem, ContentRole.FOOTNOTE, 0.9,
                    f"structural footnote: marker {parsed_fn[0]!r} present in page table",
                ))
                continue

        # 3. Repeated headers/footers detected at document level.
        if text in repeated:
            out.append(ClassifiedElement(
                elem, ContentRole.HEADER_FOOTER, 0.95, "repeated on 3+ pages",
            ))
            continue

        # 4. Watermarks (DOI download notices, library terms).
        if _matches_any(text, _WATERMARK_PATTERNS):
            out.append(ClassifiedElement(
                elem, ContentRole.WATERMARK, 0.95, "watermark pattern",
            ))
            continue

        # 5. Generic header/footer patterns (© YYYY, ISSN, lone page #, ...).
        if _matches_any(text, _HEADER_FOOTER_PATTERNS):
            out.append(ClassifiedElement(
                elem, ContentRole.HEADER_FOOTER, 0.9, "header/footer pattern",
            ))
            continue

        # 6. Section heading: META heading sets sticky role; informational
        #    heading clears it.
        if elem_type == "heading" or "header" in label:
            section_role = _detect_section_heading(text)
            if section_role:
                active = section_role
                out.append(ClassifiedElement(
                    elem, section_role, 0.95, f"META section heading: {section_role}",
                ))
                continue
            # Informational heading — break the sticky META section.
            active = None
            out.append(ClassifiedElement(
                elem, ContentRole.BODY_TEXT, 1.0, "informational heading",
            ))
            continue

        # 7. Sticky META section in effect → inherit role.
        if active:
            out.append(ClassifiedElement(
                elem, active, 0.85, f"sticky section: {active}",
            ))
            continue

        # 8. Inline patterns (single-paragraph META signals).
        inline = _detect_inline_pattern(text)
        if inline:
            out.append(ClassifiedElement(
                elem, inline, 0.8, f"inline pattern: {inline}",
            ))
            continue

        # 9. Look-like-a-TOC line even outside a Contents section
        # (dotted leader / wide gap before a trailing page number).
        if _TOC_LINE_PATTERN.search(text):
            out.append(ClassifiedElement(
                elem, ContentRole.TOC, 0.85, "TOC dotted line",
            ))
            continue

        # NOTE: we deliberately do NOT classify "Table N: ..." / "Рисунок N: ..."
        # inline as TOC. That pattern legitimately appears in body figure
        # captions inside chapters, and false-positiving them would strip
        # informative captions from RAG. The sticky-section path
        # (active = "toc") catches the TRUE TOC list under explicit
        # "ТАБЛИЦІ" / "РИСУНКИ" / "List of Figures" headings.

        # 10. Standalone "Conflict of Interest:" or similar prefix.
        prefix_role = _detect_meta_paragraph_prefix(text)
        if prefix_role:
            out.append(ClassifiedElement(
                elem, prefix_role, 0.85, f"META paragraph prefix: {prefix_role}",
            ))
            continue

        # 11. Docling marks list-of-tables/figures content with a special
        # `document_index` label. Treat as TOC regardless of rendered shape
        # (could be a table or text paragraph depending on the PDF).
        if "document_index" in label:
            out.append(ClassifiedElement(
                elem, ContentRole.TOC, 0.95, "docling label: document_index",
            ))
            continue

        # 12. Tables are always informational. Same for protocols.
        if elem_type == "table":
            out.append(ClassifiedElement(
                elem, ContentRole.TABLE, 1.0, "table element",
            ))
            continue
        if elem_type == "protocol":
            out.append(ClassifiedElement(
                elem, ContentRole.PROTOCOL, 1.0, "protocol element",
            ))
            continue

        # 12. Default — informational body text.
        out.append(ClassifiedElement(
            elem, ContentRole.BODY_TEXT, 1.0, "default body",
        ))

    return out, active


# ── Helpers ───────────────────────────────────────────────────────────────

def _matches_any(text: str, patterns: list[re.Pattern]) -> bool:
    return any(p.search(text) for p in patterns)


def _detect_section_heading(text: str) -> str | None:
    for role, patterns in _SECTION_HEADING_PATTERNS.items():
        if _matches_any(text, patterns):
            return role
    return None


def _detect_inline_pattern(text: str) -> str | None:
    for role, patterns in _INLINE_PATTERNS.items():
        if _matches_any(text, patterns):
            return role
    return None


def _detect_meta_paragraph_prefix(text: str) -> str | None:
    for role, pat in _META_PARAGRAPH_PREFIXES.items():
        if pat.search(text):
            return role
    return None


# ── Document-level summary ────────────────────────────────────────────────

def summarize_classification(
    classified_per_page: dict[int, list[ClassifiedElement]],
) -> dict[str, Any]:
    """Build the parse_reports.checks["content_classification"] payload."""
    role_counts: Counter[str] = Counter()
    low_conf: list[dict] = []

    for page_number, items in classified_per_page.items():
        for c in items:
            role_counts[c.content_role] += 1
            if c.confidence < 0.8:
                low_conf.append({
                    "page": page_number,
                    "role": c.content_role,
                    "confidence": round(c.confidence, 2),
                    "reason": c.reason,
                    "text_preview": ((c.original.get("text") or "")[:80]).strip(),
                })

    total = sum(role_counts.values())
    informational_count = sum(
        n for r, n in role_counts.items()
        if r in {x.value for x in ContentRole if x.name in (
            "BODY_TEXT", "TABLE", "PROTOCOL", "FAQ", "CLINICAL_NOTE",
        )}
    )
    meta_count = total - informational_count

    if total == 0:
        status = "info"
        detail = "no elements"
    elif len(low_conf) >= 10:
        status = "warning"
        detail = (
            f"{informational_count} informational / {meta_count} meta "
            f"({meta_count * 100 // total}% filtered) — "
            f"{len(low_conf)} low-confidence rows"
        )
    else:
        status = "ok"
        detail = (
            f"{informational_count} informational / {meta_count} meta "
            f"({meta_count * 100 // total}% filtered)"
        )

    return {
        "status": status,
        "detail": detail,
        "total_elements": total,
        "informational_count": informational_count,
        "meta_count": meta_count,
        "breakdown": dict(role_counts),
        "low_confidence_count": len(low_conf),
        "low_confidence_samples": low_conf[:10],
    }


def page_classification_summary(
    classified: list[ClassifiedElement],
) -> dict[str, Any]:
    """Per-page payload stored in parse_pages.content_classification."""
    role_counts: Counter[str] = Counter(c.content_role for c in classified)
    informational = sum(
        n for r, n in role_counts.items()
        if r in {x.value for x in ContentRole if x.name in (
            "BODY_TEXT", "TABLE", "PROTOCOL", "FAQ", "CLINICAL_NOTE",
        )}
    )
    meta = sum(role_counts.values()) - informational
    return {
        "informational_count": informational,
        "meta_count": meta,
        "roles": dict(role_counts),
    }
