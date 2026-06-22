"""Citation extraction + grounding validation per spec.md FR-3.

Three responsibilities:

1. **Extract** citations from the LLM's free-text answer. Format taught
   to the model: `[Title, Heading, p.X-Y]`. Real outputs are often
   noisier (extra commas, en-dashes, missing heading) — the parser
   tolerates that.

2. **Resolve child → master** per FR-3: when the LLM cites a
   structured-content child (e.g. `[..., p.14]` matching a per-area
   geographic chunk), the citation should point to the master picture
   (same page, but the master narrative is the citable unit). We rewrite
   the citation's metadata accordingly.

3. **Validate grounding** — each citation must map to at least one
   retrieved chunk (by document_title + page overlap). Citations that
   don't map → ungrounded → Sprint 3 will trigger refusal_grounded.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from vetdoc_agent.core.retriever import CHILD_CONTENT_TYPES, RetrievedChunk

logger = logging.getLogger(__name__)

# Permissive citation regex:
#   `[Title, Heading, p.14-15]`
#   `[Title, Heading, p. 14]`        (single page)
#   `[Title, Heading, p.14–15]`      (en-dash)
#   `[Title, p.14]`                  (heading omitted)
#
# Three groups: title, heading (optional), page_start (and optional page_end
# captured separately further down). We post-process internally because
# regex alternation for "optional middle field" gets hairy.
_CITATION_RE = re.compile(
    r"\["
    r"(?P<body>[^\[\]]+?)"   # everything inside the brackets
    r",\s*p\.?\s*"
    r"(?P<p1>\d+)"
    r"(?:\s*[-–]\s*(?P<p2>\d+))?"
    r"\s*\]",
    re.IGNORECASE,
)


@dataclass
class ParsedCitation:
    """One citation extracted from the response text."""

    raw: str                       # exact `[...]` substring as it appeared
    document_title: str            # first comma-separated field of body
    heading_path: str | None       # remaining body fields joined by comma, or None
    page_start: int
    page_end: int                  # = page_start when no range given
    # Filled by `validate_grounding` — chunk_id of the retrieved chunk
    # this citation maps to, OR None if no match (ungrounded).
    matched_chunk_id: str | None = None
    resolved_to_master: bool = False  # True if we replaced child → master


def extract_citations(text: str) -> list[ParsedCitation]:
    """Find every well-formed `[Title, Heading?, p.X-Y]` in `text`.

    De-duplicates by (document_title, page_start, page_end) — the LLM
    sometimes repeats the same citation in multiple sentences.
    """
    seen: set[tuple[str, int, int]] = set()
    out: list[ParsedCitation] = []
    for m in _CITATION_RE.finditer(text):
        body = m.group("body").strip()
        # Split on commas — first field is title, rest joined as heading.
        fields = [f.strip() for f in body.split(",")]
        title = fields[0] if fields else ""
        heading = ", ".join(fields[1:]).strip() or None
        p1 = int(m.group("p1"))
        p2 = int(m.group("p2") or p1)

        key = (title.lower(), p1, p2)
        if key in seen:
            continue
        seen.add(key)
        out.append(ParsedCitation(
            raw=m.group(0),
            document_title=title,
            heading_path=heading,
            page_start=p1,
            page_end=p2,
        ))
    return out


def _page_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """Closed-interval overlap on page numbers."""
    return not (a_end < b_start or b_end < a_start)


def validate_grounding(
    citations: list[ParsedCitation],
    chunks: list[RetrievedChunk],
) -> list[ParsedCitation]:
    """Mark each citation with the chunk it matches (or None if ungrounded).

    Match heuristic:
      1. document_title (case-insensitive substring — LLM may abbreviate
         "ESCCAP Worm Control Guideline" to "worm control").
      2. page overlap between citation's [p_start, p_end] and chunk's
         metadata [page_start, page_end].

    Mutates the citation objects in place AND returns them for ergonomics.
    """
    def _norm(s: str) -> str:
        """Sprint 4.6.2 fix — normalise separators for substring match.
        Document titles often come from filenames with mixed separators
        (e.g. ``cgqtqpf1_0720_ESCCAP_GL3__English_v19_1p``), but the
        LLM cites them in human form (``[ESCCAP GL3, p.11]``). Without
        normalisation, the substring check fails on `_` vs space, the
        citation is marked ungrounded, and the validate node refuses
        the whole answer — even though the cited chunk WAS retrieved.
        Folds underscores, dots, hyphens to single spaces and
        collapses runs."""
        import re as _re
        return _re.sub(r"\s+", " ", _re.sub(r"[_.\-]+", " ", s.lower())).strip()

    for cit in citations:
        cit.matched_chunk_id = None
        cit.resolved_to_master = False
        title_low = _norm(cit.document_title or "")

        for c in chunks:
            meta = c.metadata or {}
            chunk_title = _norm(meta.get("document_title") or "")
            if not chunk_title:
                continue

            try:
                ps = int(meta.get("page_start") or 0)
                pe = int(meta.get("page_end") or ps)
            except (TypeError, ValueError):
                continue

            if not _page_overlap(cit.page_start, cit.page_end, ps, pe):
                continue

            # Three-tier title match (Sprint 4.6.2):
            # (1) Either document_title is substring of the other (handles
            #     abbreviation + verbose forms).
            # (2) Citation title matches chunk's ``heading_path`` (handles
            #     LLM citing a section/table heading as the title).
            # (3) Citation title appears as substring of chunk body text
            #     (handles ``[Table 4, p.11]`` matching a chunk that opens
            #     with ``**Table 4: Overview...**``). Page overlap already
            #     verified above — the title check just disambiguates
            #     between multiple chunks on the same page.
            title_match = (
                title_low in chunk_title
                or chunk_title in title_low
            )
            if not title_match:
                heading = _norm(meta.get("heading_path") or "")
                if heading and (title_low in heading or heading in title_low):
                    title_match = True
            if not title_match and title_low:
                body_norm = _norm(c.document or "")[:500]
                if title_low in body_norm:
                    title_match = True
            if not title_match:
                continue

            cit.matched_chunk_id = c.chunk_id
            # Per FR-3: if the matched chunk is a structured-content child,
            # try to upgrade the citation to its master in the same chunk
            # set. The master narrative is the canonical citable unit.
            if (meta.get("content_type") in CHILD_CONTENT_TYPES):
                master = _find_master_in(chunks, child=c)
                if master is not None:
                    cit.matched_chunk_id = master.chunk_id
                    cit.resolved_to_master = True
            break  # first match wins per citation
    return citations


def _find_master_in(
    chunks: list[RetrievedChunk], *, child: RetrievedChunk,
) -> RetrievedChunk | None:
    """Locate the master chunk for a given child in the retrieved set.

    The retriever's hierarchy re-rank (Sprint 1) already pulled masters
    into the chunk list when children appeared. We look for a chunk on
    the same page with `pulled_as_master=True` AND `triggered_by_child`
    equal to our child id — that's the explicit link.

    Fallback: any chunk on the same page whose content_type ends with
    `_master`. (Handles the case where the master was already in top-K
    so wasn't marked `pulled_as_master`.)
    """
    child_page = (child.metadata or {}).get("page_start")
    for c in chunks:
        if c.chunk_id == child.chunk_id:
            continue
        if c.pulled_as_master and c.triggered_by_child == child.chunk_id:
            return c
    for c in chunks:
        if c.chunk_id == child.chunk_id:
            continue
        meta = c.metadata or {}
        ctype = meta.get("content_type") or ""
        if ctype.startswith("structured_") and ctype.endswith("_master") \
                and meta.get("page_start") == child_page:
            return c
    return None


def grounding_summary(citations: list[ParsedCitation]) -> dict:
    """Audit metrics for the validate node + agent_queries log."""
    total = len(citations)
    grounded = sum(1 for c in citations if c.matched_chunk_id)
    masters = sum(1 for c in citations if c.resolved_to_master)
    return {
        "citation_count": total,
        "grounded_count": grounded,
        "ungrounded_count": total - grounded,
        "child_to_master_resolutions": masters,
        "all_grounded": total > 0 and grounded == total,
    }


def to_dicts(citations: list[ParsedCitation]) -> list[dict]:
    """JSON-friendly representation for the API response + DB log."""
    return [
        {
            "raw": c.raw,
            "document_title": c.document_title,
            "heading_path": c.heading_path,
            "page_start": c.page_start,
            "page_end": c.page_end,
            "matched_chunk_id": c.matched_chunk_id,
            "resolved_to_master": c.resolved_to_master,
        }
        for c in citations
    ]
