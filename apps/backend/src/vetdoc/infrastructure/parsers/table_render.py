"""Render Docling table cells to Markdown.

Docling stores tables as a flat list of `table_cells` with row/col indices and
bbox. The `TableItem.text` field is empty by default — so without this helper,
the entire dosage table is lost both in the Parse Review UI and in the chunk
that the chunker emits.

For RAG (Phase 2-3) we want a Markdown table because:
  • LLMs read GitHub-style tables natively (no special handling needed),
  • the species/dose mapping is preserved per row (one of plan §0.3 invariants),
  • the format survives chunk splits — even if a long table is split, each
    sub-piece keeps the header and stays self-describing.

Footnote unfolding (added 2026-05): footnotes that live under a table
("* In specialised laboratories only", "p.i. post infection") are load-bearing
metadata. Stripping them would lie by omission; leaving them as a dangling row
or sibling text-chunk breaks the marker↔definition link in the vector index.
The fix: caller passes the page's footnote texts; we substitute markers in
cells with `(definition)` BEFORE serializing the grid, and the standalone
footnote items are filtered out upstream (content_classifier marks them META).
"""

from __future__ import annotations

import re
from typing import Any

# Markers we recognize as footnote anchors. Order matters when matching
# because `**` must win over `*` — we sort by length descending at use time.
_MARKER_CHARS = "*†‡§¶"

# Footnote whose body starts with a punctuation marker:
#   "* In specialised laboratories only"
#   "** Some other note"
#   "† A. vasorum is sometimes referred to as..."
_MARKER_FOOTNOTE = re.compile(
    r"^\s*([*†‡§¶]{1,4})\s+(\S.*)$",
    re.DOTALL,
)

# Glossary-style footnote — no punctuation marker, just `<abbrev> <expansion>`.
# Term must be a short lowercase abbreviation containing at least one period
# (p.i., e.g., i.e., a.k.a.). This is intentionally conservative so we don't
# eat regular paragraphs that happen to start with two words.
_GLOSSARY_FOOTNOTE = re.compile(
    r"^\s*([a-z]+(?:\.[a-z]+)+\.?)\s+(\S.+)$",
)

# Digit-leading footnote — "1 Potential competent vector..."  "2 ..."
# Markers are 1–2 digits (footnotes ≥100 don't happen in practice). The
# definition body must start with a non-digit character to avoid eating a
# numeric measurement like "10 5 mg/kg" (degenerate but defensive).
_DIGIT_FOOTNOTE = re.compile(
    r"^\s*(\d{1,2})\s+([^\d\s].+)$",
)


def parse_footnote(text: str) -> tuple[str, str] | None:
    """Parse a footnote text into ``(marker, definition)``.

    Returns ``None`` if the text doesn't look like a footnote — caller should
    leave that item untouched. Three shapes are recognized:

      * Marker form: ``"* In specialised laboratories only"`` → ``("*", "In specialised laboratories only")``.
      * Glossary form: ``"p.i. post infection"`` → ``("p.i.", "post infection")``.
      * Digit form (2026-05-24): ``"1 Potential competent vector..."`` →
        ``("1", "Potential competent vector...")``. Markers are 1–2 digits;
        definition must start with a non-digit so dose entries like
        ``"10 5 mg/kg"`` don't masquerade as footnotes.

    Anything else (single-token, no marker, no abbreviation) returns ``None``.
    """
    if not text:
        return None
    stripped = text.strip()
    if not stripped:
        return None

    m = _MARKER_FOOTNOTE.match(stripped)
    if m:
        return m.group(1), m.group(2).strip()

    g = _GLOSSARY_FOOTNOTE.match(stripped)
    if g:
        return g.group(1), g.group(2).strip()

    d = _DIGIT_FOOTNOTE.match(stripped)
    if d:
        return d.group(1), d.group(2).strip()

    return None


def _unfold_marker_in_cell(text: str, marker: str, definition: str) -> str:
    """Replace every "real" marker occurrence in ``text`` with ``(definition)``.

    A "real" occurrence is the marker character(s) followed by sentence
    punctuation, whitespace, or end-of-string — i.e. ``worms*.`` matches but
    ``*Echinococcus*`` (markdown italics, hypothetical) does NOT match the
    leading asterisk. Catches the common patterns in vet textbooks without
    eating decorative asterisks.
    """
    if not marker or not definition:
        return text
    # Escape because markers contain `*` which is a regex metacharacter.
    pattern = re.compile(
        re.escape(marker) + r"(?=[\s.,;:!?)\]]|$)",
    )
    return pattern.sub(f" ({definition})", text)


def _unfold_glossary_in_cell(text: str, term: str, expansion: str) -> str:
    """Expand the FIRST occurrence of ``term`` in ``text`` to ``term (expansion)``.

    Only one expansion per cell to avoid spam (e.g. a cell that says
    "10 days p.i." gets the expansion once; a cell with two "p.i." mentions
    gets the expansion on the first, then context carries to the second).
    """
    if not term or not expansion:
        return text
    pattern = re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)")
    return pattern.sub(f"{term} ({expansion})", text, count=1)


# Compound pattern for digit-style markers in a cell. Word-boundary on
# both sides + lookbehind/lookahead guards block the common digit-as-data
# shapes that would otherwise false-positive even when the marker is
# legitimately in the footnote set:
#   `(1-3 weeks)`  — `1` followed by `-` → blocked by `(?![-.\d])`.
#   `1.5 mg/kg`    — `1` followed by `.` → blocked.
#   `(1) Group A`  — `1` preceded by `(` → blocked by `(?<![(\d])` (M2 2026-05-24).
#   `[2] note`     — `2` preceded by `[` → blocked.
#   `13`           — caught by `\b` on the right (two-digit number).
# Lookbehind `(?<![(\[\d])` covers:
#   • `(` — enumeration `(1)`, `(2)` in cell layouts;
#   • `[` — bracketed enumeration `[1]`;
#   • `\d` — middle of multi-digit number (defensive; `\b` already covers).
# The remaining false-positive shape — bare ``5 mg/kg`` when ``5`` is in
# the table's footnote set — is rare in practice (footnotes are sequential
# 1/2/3, rarely 5+) and is documented as MVP limitation. Per-table
# scoping (`collect_footnotes_for_table`) keeps the footnote set narrow.
_DIGIT_MARKER_IN_CELL = re.compile(
    r"(?<![(\[\d])\b(\d{1,2})\b(?![-.\d])",
)


def _unfold_digit_marker_in_cell(text: str, marker: str, definition: str) -> str:
    """Replace digit-style footnote markers in ``text`` with ``(definition)``.

    Only accepts the marker in *terminal* positions (end of cell, before
    punctuation, or before a capitalised next token) so common cell content
    like ``"5 mg/kg"`` / ``"week 1 post infection"`` / ``"Dose 1 g"`` won't
    falsely unfold even when marker "5"/"1" appears in the page's footnote
    set. Caller already filters by the page's footnote set; this pattern is
    a second line of defence for digits specifically because they collide
    with normal cell content far more easily than `*` does.
    """
    if not marker or not definition or not marker.isdigit():
        return text

    def _replace(m: re.Match[str]) -> str:
        if m.group(1) != marker:
            return m.group(0)
        # Keep everything after the matched digit (whitespace, punctuation,
        # capitalised letter via lookahead) unchanged so layout survives.
        tail = m.group(0)[len(m.group(1)):]
        return f"({definition}){tail}"

    return _DIGIT_MARKER_IN_CELL.sub(_replace, text)


def unfold_footnotes(text: str, footnotes: list[tuple[str, str]]) -> str:
    """Apply all footnote substitutions to a single string.

    Three marker classes are handled (see ``parse_footnote``):
      * ``*``/``**``/``†``/``‡``/``§``/``¶`` — punctuation-based; longest-first
        so ``**`` wins over ``*`` and decorative asterisks survive.
      * digit (``"1"``, ``"2"``, …, ``"99"``) — strict word-boundary +
        end-of-clause lookahead so dose cells (``"5 mg/kg"``) don't unfold.
        Longest-first so ``"12"`` resolves before ``"1"`` would consume
        the first digit.
      * glossary (``"p.i."``, ``"i.e."``) — first occurrence only.
    """
    if not text or not footnotes:
        return text

    punct_markers = [(m, d) for m, d in footnotes if m and m[0] in _MARKER_CHARS]
    digit_markers = [(m, d) for m, d in footnotes if m and m.isdigit()]
    glossary = [
        (m, d)
        for m, d in footnotes
        if m and m[0] not in _MARKER_CHARS and not m.isdigit()
    ]

    for marker, definition in sorted(punct_markers, key=lambda x: -len(x[0])):
        text = _unfold_marker_in_cell(text, marker, definition)
    for marker, definition in sorted(digit_markers, key=lambda x: -len(x[0])):
        text = _unfold_digit_marker_in_cell(text, marker, definition)
    for term, expansion in glossary:
        text = _unfold_glossary_in_cell(text, term, expansion)
    return text


def render_table_to_markdown(
    table_data: dict[str, Any],
    *,
    footnotes: list[tuple[str, str]] | None = None,
) -> str:
    """Convert a Docling ``table.data`` dict to a GitHub-Markdown table.

    ``footnotes`` is an optional list of ``(marker, definition)`` pairs (the
    output of :func:`parse_footnote` on each footnote-labeled text item that
    sits on the same page). When provided, markers inside cells are substituted
    with the definition inline so the resulting chunk is self-contained.

    Falls back to an empty string if the structure is unrecognized — caller
    should treat that as "table content unavailable" rather than crashing.
    """
    if not table_data or not isinstance(table_data, dict):
        return ""

    cells = table_data.get("table_cells") or []
    if not cells:
        return ""

    num_rows = int(table_data.get("num_rows") or 0)
    num_cols = int(table_data.get("num_cols") or 0)

    if num_rows <= 0 or num_cols <= 0:
        # Infer from cell indices if Docling didn't fill these.
        for c in cells:
            num_rows = max(num_rows, int(c.get("end_row_offset_idx", 0)))
            num_cols = max(num_cols, int(c.get("end_col_offset_idx", 0)))
        if num_rows <= 0 or num_cols <= 0:
            return ""

    # Build a 2D grid of strings, defaulting to "".
    grid: list[list[str]] = [["" for _ in range(num_cols)] for _ in range(num_rows)]
    header_rows: set[int] = set()

    for cell in cells:
        text = (cell.get("text") or "").strip()
        # Cells with text only — skip blank ones to avoid `\n` noise.
        if not text:
            continue
        if footnotes:
            text = unfold_footnotes(text, footnotes)
        r0 = int(cell.get("start_row_offset_idx", 0))
        r1 = int(cell.get("end_row_offset_idx", r0))
        c0 = int(cell.get("start_col_offset_idx", 0))
        c1 = int(cell.get("end_col_offset_idx", c0))
        if cell.get("column_header"):
            for r in range(r0, max(r1, r0 + 1)):
                header_rows.add(r)
        # Place merged-cell text ONLY in the top-left position of its span,
        # leaving the rest of the spanned grid empty. Previously we duplicated
        # the text across every (r, c) the cell covered — which turned a
        # category sub-header "Tapeworms" (one merged cell across 6 columns)
        # into "| Tapeworms | Tapeworms | Tapeworms | Tapeworms | Tapeworms |
        # Tapeworms |", over-weighting the word in the embedding by 6× and
        # skewing vector-search ranking. GFM accepts empty cells inside a row.
        if 0 <= r0 < num_rows and 0 <= c0 < num_cols:
            if not grid[r0][c0]:
                grid[r0][c0] = _escape_md_cell(text)

    # Build Markdown. If Docling marked at least one row as column_header,
    # we use the FIRST such row as the visual header. Otherwise we treat row 0
    # as the header (most veterinary tables follow that convention).
    if header_rows:
        header_idx = min(header_rows)
    else:
        header_idx = 0

    header = grid[header_idx]
    body_rows = [grid[i] for i in range(num_rows) if i != header_idx]

    # If the header is empty, synthesize generic column titles to avoid an
    # invalid Markdown table (`| | | |` produces no rendered output).
    if all(not c for c in header):
        header = [f"col{i + 1}" for i in range(num_cols)]

    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * num_cols) + " |",
    ]
    for row in body_rows:
        # Skip rows that are entirely empty — Docling sometimes emits a
        # trailing blank row from page-spanning detection.
        if not any(cell.strip() for cell in row):
            continue
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _iter_page_footnote_items(
    text_items: list[dict],
    page_no: int,
    *,
    tables: list[dict] | None = None,
    dedup_by_marker: bool = True,
):
    """Yield ``(self_ref, marker, definition)`` for each text-item on
    ``page_no`` that qualifies as a footnote.

    Three OR-signals decide qualification — see ``collect_page_footnotes``
    for the rationale.

    Dedup behaviour (C2 unification 2026-05-24):
      • ``dedup_by_marker=True`` (default) — first occurrence wins. Use this
        for collectors that produce a flat unfold table (``collect_page_footnotes``);
        a page with conflicting `1` from two tables would otherwise emit two
        unfold rules with the same key and `render_table_to_markdown` would
        non-deterministically pick one.
      • ``dedup_by_marker=False`` — emit every footnote-shaped item even when
        markers collide. Use this for collectors tracking source refs
        (``collect_page_footnote_refs``) — the chunker must skip every
        footnote-source paragraph, including the "loser" of a marker collision
        whose definition was inlined into a different table by
        ``collect_footnotes_for_table``.
    """
    # Build the set of footnote markers actually used in this page's table
    # cells. Used by signal (3) to confirm a marker is "live" before
    # promoting a stylistic-asterisk paragraph to footnote.
    #
    # Two anchor flavours are scanned:
    #   • Punctuation markers `*`, `**`, `†`, `‡`, `§`, `¶` followed by
    #     punctuation/whitespace/end.
    #   • Digit markers `1`-`99` in *terminal* positions only — end of cell,
    #     before punctuation, or before a capitalised next word. Same
    #     stricter rule the unfolder uses (`_DIGIT_MARKER_IN_CELL`); without
    #     it, dose cells like "5 mg/kg" would push "5" into the marker set
    #     and false-positive on body paragraphs starting with "5 …".
    page_table_markers: set[str] = set()
    if tables:
        for tbl in tables:
            if not any(
                (p or {}).get("page_no") == page_no
                for p in (tbl.get("prov") or [])
            ):
                continue
            cells = (tbl.get("data") or {}).get("table_cells") or []
            for cell in cells:
                ctext = (cell.get("text") or "")
                if not ctext:
                    continue
                for m in re.finditer(
                    r"([*†‡§¶]{1,4})(?=[\s.,;:!?)\]]|$)", ctext,
                ):
                    page_table_markers.add(m.group(1))
                for m in _DIGIT_MARKER_IN_CELL.finditer(ctext):
                    page_table_markers.add(m.group(1))

    seen_markers: set[str] = set()
    for item in text_items:
        if not any(
            (p or {}).get("page_no") == page_no
            for p in (item.get("prov") or [])
        ):
            continue
        label = (item.get("label") or "").lower()
        role = (item.get("content_role") or "").lower()
        is_labelled_footnote = label == "footnote" or role == "footnote"

        parsed = parse_footnote(item.get("text") or "")
        if not parsed:
            continue

        marker = parsed[0]
        is_marker_in_table = (
            bool(page_table_markers)
            and marker in page_table_markers
            and marker
            and (marker[0] in _MARKER_CHARS or marker.isdigit())
        )

        if not (is_labelled_footnote or is_marker_in_table):
            continue

        if dedup_by_marker:
            if marker in seen_markers:
                continue
            seen_markers.add(marker)

        yield (item.get("self_ref") or "", marker, parsed[1])


def collect_page_footnotes(
    text_items: list[dict],
    page_no: int,
    *,
    tables: list[dict] | None = None,
) -> list[tuple[str, str]]:
    """Scan ``text_items`` for entries on ``page_no`` that look like footnotes
    and parse each into ``(marker, definition)`` pairs.

    A footnote is recognized by ANY of three signals:
      1. Docling tagged the item with ``label="footnote"`` (most common).
      2. The content classifier / reviewer set ``content_role="footnote"``
         — covers the case where Docling missed the footnote labeling
         (worm-control p.32: same "* There are different species..." text
         Docling labeled "text" on this page but "footnote" on p.30;
         classifier retro-patch tagged role on both).
      3. **Structural** (2026-05-24) — text whose ``parse_footnote(text)``
         returns a marker, AND the marker actually occurs as a footnote
         anchor in at least one ``table_cells.text`` of the supplied
         ``tables`` (filtered to the same page). Requires ``tables`` to
         be passed; without it this signal is inert (backward compatible
         with old callers).

         Two-sided coupling (`parse_footnote` recognized it + marker is
         really in a cell) defends against false positives — a body
         paragraph that happens to start with `*` as a stylistic choice
         won't be collected if no table cell on the page actually uses
         the same `*` as a footnote anchor.

    Designed to be called by the chunker and the parse-review API so the
    renderer gets the same footnotes both upstream and in the UI.
    """
    return [
        (m, d)
        for _ref, m, d in _iter_page_footnote_items(
            text_items, page_no, tables=tables,
        )
    ]


def collect_page_footnote_refs(
    text_items: list[dict],
    page_no: int,
    *,
    tables: list[dict] | None = None,
) -> set[str]:
    """Return the ``self_ref`` set of every text-item on ``page_no`` that
    qualifies as a footnote (via any of the three signals used by
    ``collect_page_footnotes``).

    Used by the chunker to mark these refs as "consumed" — they were
    folded into a table cell via ``render_table_to_markdown(footnotes=…)``
    and must NOT also be emitted as standalone body chunks. Without this,
    a page with a Malassezia table + structural footnotes
    (Ukrainian dermatology fixture p.15) produces TWO copies of the
    definition in Chroma: once inline in the table cell, once as a
    separate body paragraph. RAG retrieval gets duplicated content,
    and Phase 2 grounded_check sees two near-identical citations.

    Note: this is independent of ``content_role`` filtering. Even if the
    classifier hasn't tagged the source text item as ``role=footnote``
    (e.g. parsed.json was produced before the FR-QA8 2026-05-24
    structural-classifier extension), the chunker still skips it because
    the SAME three signals that drove unfolding into the table cell
    drive the skip here.

    Per-table scoping caveat (FR-QA8 2026-05-24): unlike
    ``collect_page_footnotes`` which dedups by marker (page-wide), this
    collector keeps EVERY footnote-source ref by passing
    ``dedup_by_marker=False`` to the unified ``_iter_page_footnote_items``.
    A page with two tables both using marker ``1`` has TWO source
    paragraphs (one per table); the chunker must skip both, otherwise
    the second table's footnote leaks as a body chunk even though its
    definition has already been inlined into the table cell via
    ``collect_footnotes_for_table``.
    """
    return {
        ref
        for ref, _m, _d in _iter_page_footnote_items(
            text_items, page_no, tables=tables, dedup_by_marker=False,
        )
        if ref
    }


# ────────────── Per-table footnote scoping (2026-05-24) ──────────────────
#
# A page can carry several tables, each with its own `1`/`2` footnote anchors
# pointing to DIFFERENT definitions. The page-level collector deduplicates by
# marker — first definition wins — so a naive caller will unfold Table A's
# "1 def-A" into Table B's "subclinical 1" cell, and lose Table B's own
# "1 def-B" entirely.
#
# Fix: walk the body in reading order; for each table, the footnotes are the
# text items that follow IT and precede the next *structural separator*
# (next table, next picture, section_header, caption, page_footer). Same-page
# constraint enforced through the walker pages map.

_TABLE_FN_SEPARATOR_LABELS = frozenset({
    "section_header",
    "caption",
    "page_footer",
    "page_header",
})


def collect_footnotes_for_table(
    parsed_data: dict,
    table_self_ref: str,
    *,
    pages_seq: dict[int, list[tuple[dict, str]]] | None = None,
) -> list[tuple[str, str]]:
    """Footnotes scoped to a single table.

    Walks ``parsed_data`` (the raw Docling-style dict — same shape used by
    ``walk_pages``) in reading order. Once the target table is reached, every
    subsequent text item whose body parses as a footnote (via
    :func:`parse_footnote`) is collected, until a structural separator
    closes the scope:

      * next table or picture on the page → end of scope.
      * text item with label ∈ ``_TABLE_FN_SEPARATOR_LABELS`` → end of scope.

    Returns ``[]`` when the table is not found or has no following footnotes.
    Deduplicates by marker (first occurrence wins) so a malformed page with
    two ``"1 ..."`` items in the same scope only keeps the first.

    Why a separate function: ``collect_page_footnotes`` collapses the entire
    page into one footnote set; that's wrong for pages with multiple tables
    carrying overlapping markers. Callers that render *one specific table*
    (parse_review API, chunker) should use this scoped collector; the page-
    wide one stays as the backstop for the chunker's dedup ref set, where
    we want to drop ALL footnote-source paragraphs regardless of association.

    Performance (C3 2026-05-24): callers that resolve footnotes for many
    tables in the same document should pass ``pages_seq`` (the cached
    ``walk_pages(parsed_data)`` result). Without it, this function calls
    ``walk_pages`` itself on every invocation — O(tables × body-children)
    for the document, which becomes noticeable on books with hundreds of
    tables. Chunker and parse_review API both already compute the walker
    once per request.

    Page-spanning tables (M1 2026-05-24): a table whose ``prov`` lists
    multiple ``page_no`` values has footnotes scattered across those
    pages. This function scans EACH page where the table appears, in
    page-number order, and stops at the first structural separator on
    any of them. Without this, a table that spans pages 5-6 with
    footnotes living on page 6 would return an empty set because the
    function only saw the table's first page.
    """
    if pages_seq is None:
        # Locally import to avoid an import cycle at module load time —
        # document_walker doesn't import table_render, but table_render is
        # loaded before document_walker in some test entry points.
        from .document_walker import walk_pages
        pages_seq = walk_pages(parsed_data)

    # M1 (2026-05-24): a page-spanning table's `prov` field lists every page
    # it appears on, but `walk_pages` yields the table only on the FIRST page
    # (it groups by `prov[0].page_no`). So we read the prov field directly
    # from the parsed data to get the full page set and scan each page in
    # ascending order. Without this, a table that spans pages 5-6 with
    # footnotes living on page 6 returned an empty footnote list because the
    # walker output only showed the table on page 5 and the scope never
    # found anything else.
    target_pages: list[int] = []
    target_table_item: dict | None = None
    for tbl in (parsed_data.get("tables") or []):
        if tbl.get("self_ref") == table_self_ref:
            target_table_item = tbl
            prov_pages = {
                (p or {}).get("page_no")
                for p in (tbl.get("prov") or [])
                if (p or {}).get("page_no") is not None
            }
            target_pages = sorted(int(pn) for pn in prov_pages)
            break

    if not target_pages or target_table_item is None:
        return []

    out: list[tuple[str, str]] = []
    seen_markers: set[str] = set()
    in_scope = False
    for pn in target_pages:
        for item, kind in pages_seq[pn]:
            if not in_scope:
                if item.get("self_ref") == table_self_ref:
                    in_scope = True
                continue
            # In scope — accumulate footnote-shaped text items until a separator.
            if kind in ("tables", "pictures"):
                return out
            label = (item.get("label") or "").lower()
            if label in _TABLE_FN_SEPARATOR_LABELS:
                return out
            text = item.get("text") or ""
            parsed = parse_footnote(text)
            if not parsed:
                continue
            marker = parsed[0]
            if marker in seen_markers:
                continue
            seen_markers.add(marker)
            out.append(parsed)
    return out


def _escape_md_cell(text: str) -> str:
    """Make a cell safe for inclusion in a `| a | b |` row.

    Pipes and newlines break the row layout; the rest stays untouched so the
    chunk text is still recognizable.
    """
    return text.replace("|", "\\|").replace("\n", " ").strip()
