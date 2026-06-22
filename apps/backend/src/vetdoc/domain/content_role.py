"""Content role — what kind of element is this in the document?

Decoupled from `content_type` (text/table/image_caption/protocol) on purpose:
content_type describes the SHAPE, content_role describes the PURPOSE.
A `text` paragraph can be `body_text` (chunk it) or `references` (skip it).

Filtered chunks save embedding cost AND improve Phase 2 retrieval precision —
without filtering, a search for "amoxicillin dose for cat" can return a
References entry that just happens to mention amoxicillin in a paper title.

A reviewer can override the auto-assigned role per element (slice 3) — that's
why we keep this as a string enum on the element rather than a binary
include/exclude flag.
"""

from enum import StrEnum


class ContentRole(StrEnum):
    # ── INFORMATIONAL: chunked, embedded, retrievable in Phase 2 ──
    BODY_TEXT = "body_text"           # paragraphs, descriptions
    TABLE = "table"                   # data tables (dosing, protocols)
    PROTOCOL = "protocol"             # step-by-step instructions
    FAQ = "faq"                       # question/answer pairs
    CLINICAL_NOTE = "clinical_note"   # warnings, callouts ("WARNING:...")
    # Phase 5 Sprint 4.6 (D-13): LLM emits these via PROMPT_ROLE_V1
    # closed set. Sprint 4.5 auto-flip wrote them into content_role,
    # but they weren't in _INFORMATIONAL → chunker silently dropped.
    # Now informational so the headings/captions reach the chunker
    # (where heading_path + table-caption inlining mechanisms handle
    # them structurally — they don't necessarily produce STANDALONE
    # chunks).
    SECTION_HEADER = "section_header"
    CAPTION = "caption"

    # ── META: skipped by the chunker, still kept on disk + UI for review ──
    HEADER_FOOTER = "header_footer"     # repeated page banners, journal title, copyright
    PAGE_NUMBER = "page_number"
    WATERMARK = "watermark"             # DOI download notices, "Wiley Online Library..."
    LEGAL = "legal"                     # T&C, Creative Commons notices
    TOC = "toc"                         # Table of Contents lines
    REFERENCES = "references"           # bibliography entries
    ACKNOWLEDGEMENTS = "ack"            # funding + people thanked
    AUTHOR_INFO = "author_info"        # affiliations, ORCID, corresponding author
    CONFLICT_OF_INTEREST = "coi"
    AUTHOR_CONTRIBUTIONS = "contrib"   # CRediT statements
    ABBREVIATIONS = "abbreviations"    # may become a separate `glossary` chunk in slice 3
    SUBMISSION_INFO = "submission"     # received/revised/accepted/published dates
    COVER_PAGE = "cover_page"          # bare logos, dust jackets
    EDITORIAL = "editorial"            # editor's notes, errata
    CROSS_REFERENCE = "cross_reference"  # "see Table X", "refer to Chapter Y" — pointers without content; RAG-toxic
    FOOTNOTE = "footnote"               # asterisk/dagger qualifiers and glossary defs that live under tables;
                                         # the table renderer unfolds them inline into cells, then the standalone
                                         # item is filtered so dangling "* In specialised labs only" doesn't chunk alone


_INFORMATIONAL = frozenset({
    ContentRole.BODY_TEXT,
    ContentRole.TABLE,
    ContentRole.PROTOCOL,
    ContentRole.FAQ,
    ContentRole.CLINICAL_NOTE,
    # Sprint 4.6 D-13: see ContentRole class docstring above.
    ContentRole.SECTION_HEADER,
    ContentRole.CAPTION,
})


def informational_roles() -> frozenset[str]:
    """Roles whose elements get chunked and embedded."""
    return _INFORMATIONAL


def meta_roles() -> frozenset[str]:
    """Roles whose elements are kept for review but not chunked."""
    return frozenset(set(ContentRole) - _INFORMATIONAL)


def is_informational(role: str | None) -> bool:
    """True for None too — unknown role defaults to informational so we never
    accidentally drop content because we forgot to classify it."""
    if role is None or role == "":
        return True
    return role in _INFORMATIONAL
