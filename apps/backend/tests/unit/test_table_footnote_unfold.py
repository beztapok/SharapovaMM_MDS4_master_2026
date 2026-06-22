"""Regression tests for footnote unfolding in table_render.

Triggered by the worm-control textbook (doc c8333f56): tables like
"Worm species × Clinical signs × Material × Diagnosis" include cells with
asterisk markers (``... under 50 worms*``) and abbreviation references
(``10 days p.i.``). The footnote definitions live as separate text items
on the same page with Docling ``label=footnote``:

  * ``* In specialised laboratories only``
  * ``p.i. post infection``

Without unfolding, the table chunk reaches RAG with bare markers and the
agent loses the qualification ("PCR works *only in specialised labs*") and
the abbreviation expansion ("p.i.").
"""

from __future__ import annotations

from vetdoc.infrastructure.parsers.table_render import (
    collect_footnotes_for_table,
    collect_page_footnotes,
    parse_footnote,
    render_table_to_markdown,
    unfold_footnotes,
)


# ─────────────────────────────── parse_footnote ──────────────────────────────


def test_parse_footnote_single_asterisk():
    assert parse_footnote("* In specialised laboratories only") == (
        "*",
        "In specialised laboratories only",
    )


def test_parse_footnote_double_asterisk():
    assert parse_footnote("** acid") == ("**", "acid")


def test_parse_footnote_dagger():
    assert parse_footnote(
        "† A. vasorum is sometimes referred to as a lungworm",
    ) == ("†", "A. vasorum is sometimes referred to as a lungworm")


def test_parse_footnote_glossary_pi():
    assert parse_footnote("p.i. post infection") == ("p.i.", "post infection")


def test_parse_footnote_glossary_ie():
    assert parse_footnote("i.e. that is") == ("i.e.", "that is")


def test_parse_footnote_rejects_plain_text():
    """A regular paragraph must not be mistaken for a footnote — the
    classifier already filtered to label=footnote, but defense-in-depth."""
    assert parse_footnote("Echinococcus is a tapeworm.") is None
    assert parse_footnote("") is None
    assert parse_footnote("   ") is None


def test_parse_footnote_rejects_marker_only():
    """Marker without any definition body."""
    assert parse_footnote("*") is None
    assert parse_footnote("**") is None
    assert parse_footnote("† ") is None


# ─────────────────────────────── unfold_footnotes ────────────────────────────


def test_unfold_marker_at_end_of_word_then_period():
    """The most common shape from the worm-control table."""
    cell = (
        "Sensitivity more than 90% if more than 50 worms are present, "
        "less if under 50 worms*."
    )
    out = unfold_footnotes(cell, [("*", "In specialised laboratories only")])
    assert "(In specialised laboratories only)" in out
    assert " worms*." not in out
    # Trailing period stays where it belongs.
    assert out.endswith(".")


def test_unfold_marker_multiple_occurrences():
    """Author may put the same marker on two claims in one cell."""
    cell = (
        "less if under 50 worms*. PCR/sequencing allows species "
        "identification (from isolated eggs or proglottids)*."
    )
    out = unfold_footnotes(cell, [("*", "In specialised laboratories only")])
    # Both asterisks unfolded — agent gets the scope qualifier next to each claim.
    assert out.count("(In specialised laboratories only)") == 2
    assert "*" not in out


def test_unfold_double_asterisk_wins_over_single():
    """If both ``*`` and ``**`` exist, ``**`` must replace first, otherwise
    ``*`` eats one of the asterisks of ``**`` and leaves a stray."""
    cell = "result was X**, but** worms* present."
    out = unfold_footnotes(
        cell,
        [("*", "single-star meaning"), ("**", "double-star meaning")],
    )
    assert "(double-star meaning)" in out
    assert "(single-star meaning)" in out
    # No raw asterisks left in the cell.
    assert "*" not in out


def test_unfold_glossary_expansion_once_per_cell():
    """Glossary expansion fires only on the FIRST occurrence per cell to
    avoid spam — the agent gets the expansion in context, subsequent uses
    inherit it."""
    cell = "10 days p.i. → check counts at day 30 p.i."
    out = unfold_footnotes(cell, [("p.i.", "post infection")])
    assert "p.i. (post infection)" in out
    # Second p.i. stays bare — no double-expansion.
    assert out.count("(post infection)") == 1


def test_unfold_leaves_text_alone_when_no_footnotes():
    """No footnotes → identity."""
    cell = "Toxocara canis eggs in faeces."
    assert unfold_footnotes(cell, []) == cell
    assert unfold_footnotes(cell, None) == cell  # type: ignore[arg-type]


def test_unfold_does_not_eat_leading_asterisk():
    """Hypothetical markdown italics ``*Echinococcus*`` must NOT trigger the
    leading-asterisk substitution. We only unfold when the marker is followed
    by sentence punctuation, whitespace, or end-of-string."""
    cell = "Some *Echinococcus* species."
    out = unfold_footnotes(cell, [("*", "definition")])
    # The opening * (followed by 'E') stays; the closing * (followed by space)
    # is treated as a marker. Acceptable tradeoff — italic markup in cells is
    # exceedingly rare and would normally come through as italic font, not `*`.
    assert "*Echinococcus" in out  # leading asterisk untouched


def test_unfold_marker_with_no_definition_is_noop():
    """parse_footnote rejects marker-only items so we shouldn't get this in
    practice, but if a caller passes ``("*", "")`` we must not blow up."""
    cell = "worms*."
    assert unfold_footnotes(cell, [("*", "")]) == cell


# ────────────────── render_table_to_markdown integration ─────────────────────


def _worm_table_data() -> dict:
    """Minimal worm-control fixture — Echinococcus row + diagnosis cell."""
    return {
        "num_rows": 2,
        "num_cols": 4,
        "table_cells": [
            # Header row
            {
                "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                "text": "Species", "column_header": True,
            },
            {
                "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                "text": "Signs", "column_header": True,
            },
            {
                "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                "start_col_offset_idx": 2, "end_col_offset_idx": 3,
                "text": "Material", "column_header": True,
            },
            {
                "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                "start_col_offset_idx": 3, "end_col_offset_idx": 4,
                "text": "Diagnosis", "column_header": True,
            },
            # Body row — the Echinococcus diagnosis cell carries two markers.
            {
                "start_row_offset_idx": 1, "end_row_offset_idx": 2,
                "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                "text": "Echinococcus granulosus",
            },
            {
                "start_row_offset_idx": 1, "end_row_offset_idx": 2,
                "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                "text": "Asymptomatic",
            },
            {
                "start_row_offset_idx": 1, "end_row_offset_idx": 2,
                "start_col_offset_idx": 2, "end_col_offset_idx": 3,
                "text": "At least 10 g faeces",
            },
            {
                "start_row_offset_idx": 1, "end_row_offset_idx": 2,
                "start_col_offset_idx": 3, "end_col_offset_idx": 4,
                "text": (
                    "Coproantigen detection enables detection of prepatent "
                    "infections 10 days p.i. PCR/sequencing allows species "
                    "identification*."
                ),
            },
        ],
    }


def test_render_without_footnotes_keeps_markers():
    """Backwards compatibility — no footnotes passed → identical to old output."""
    out = render_table_to_markdown(_worm_table_data())
    assert "10 days p.i." in out
    assert "identification*." in out


def test_render_with_footnotes_unfolds_both():
    """The two footnotes from the worm-control textbook fold inline."""
    footnotes = [
        ("*", "In specialised laboratories only"),
        ("p.i.", "post infection"),
    ]
    out = render_table_to_markdown(_worm_table_data(), footnotes=footnotes)
    # Asterisk gone, scope qualifier inlined where the marker stood.
    assert "identification*." not in out
    assert "(In specialised laboratories only)" in out
    # Abbreviation expanded at first sight, raw form preserved in front of it.
    assert "p.i. (post infection)" in out


def test_render_with_footnotes_preserves_table_shape():
    """Unfolding must not corrupt the GFM table syntax (no orphan pipes,
    same column count, header row intact)."""
    footnotes = [("*", "In specialised laboratories only")]
    out = render_table_to_markdown(_worm_table_data(), footnotes=footnotes)
    lines = out.splitlines()
    # First line is the header — 4 columns means 5 pipes.
    assert lines[0].count("|") == 5
    # Separator line: same column count.
    assert lines[1].count("|") == 5
    # Every body row has 5 pipes too — unfolded text must not break the row.
    for line in lines[2:]:
        if line.strip():
            assert line.count("|") == 5, f"row corrupted: {line!r}"


# ─────────────────────── collect_page_footnotes ─────────────────────────────


def test_collect_page_footnotes_filters_by_label_and_page():
    """Only items with label=footnote on the requested page are returned."""
    texts = [
        # Right page, right label, marker form.
        {
            "label": "footnote",
            "text": "* In specialised laboratories only",
            "prov": [{"page_no": 36}],
        },
        # Right page, right label, glossary form.
        {
            "label": "footnote",
            "text": "p.i. post infection",
            "prov": [{"page_no": 36}],
        },
        # Wrong page — must be skipped.
        {
            "label": "footnote",
            "text": "* something else",
            "prov": [{"page_no": 37}],
        },
        # Right page but not a footnote.
        {
            "label": "body_text",
            "text": "Echinococcus is a tapeworm.",
            "prov": [{"page_no": 36}],
        },
        # Footnote-labeled but un-parseable — must be silently skipped.
        {
            "label": "footnote",
            "text": "**",
            "prov": [{"page_no": 36}],
        },
    ]
    out = collect_page_footnotes(texts, page_no=36)
    assert ("*", "In specialised laboratories only") in out
    assert ("p.i.", "post infection") in out
    assert len(out) == 2


def test_collect_page_footnotes_empty_when_none_on_page():
    """No matching items → empty list, never None."""
    texts = [
        {
            "label": "footnote",
            "text": "* foo",
            "prov": [{"page_no": 5}],
        },
    ]
    assert collect_page_footnotes(texts, page_no=10) == []
    assert collect_page_footnotes([], page_no=10) == []


def test_collect_page_footnotes_matches_by_content_role():
    """When Docling mis-labels a footnote as plain `text` but the classifier
    (or a retro-patch) sets ``content_role='footnote'``, the unfold step must
    still pick it up — otherwise the cell asterisk stays bare.

    Real case: worm-control doc c8333f56 page 32 has the same
    "* There are different species..." footnote that Docling labels
    'footnote' on page 30 but 'text' on page 32. With role-based matching,
    the unfold catches both.
    """
    texts = [
        {
            # Docling label is "text" (mis-labeled) but role was patched.
            "label": "text",
            "content_role": "footnote",
            "text": "* In specialised laboratories only",
            "prov": [{"page_no": 32}],
        },
    ]
    out = collect_page_footnotes(texts, page_no=32)
    assert out == [("*", "In specialised laboratories only")]


def test_collect_page_footnotes_label_or_role_either_works():
    """Both signals work independently — label OR role triggers the match."""
    texts = [
        # label only
        {"label": "footnote", "content_role": None,
         "text": "* via label", "prov": [{"page_no": 1}]},
        # role only
        {"label": "text", "content_role": "footnote",
         "text": "** via role", "prov": [{"page_no": 1}]},
        # neither — should be ignored
        {"label": "text", "content_role": "body_text",
         "text": "* nope", "prov": [{"page_no": 1}]},
    ]
    out = collect_page_footnotes(texts, page_no=1)
    markers = sorted(m for m, _ in out)
    assert markers == ["*", "**"]


# ──────────────────── Structural signal (FR-QA8 extension 2026-05-24) ────────


def _table_with_cell_marker(marker: str, page_no: int = 15) -> dict:
    """Minimal Docling table dict with a single cell that ends with the
    given marker (e.g. ``Вид*``). Used to seed the page-table-markers set
    that the structural signal of collect_page_footnotes checks against."""
    return {
        "prov": [{"page_no": page_no}],
        "data": {
            "num_rows": 1,
            "num_cols": 1,
            "table_cells": [
                {
                    "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                    "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                    "text": f"Вид{marker}",
                    "column_header": True,
                },
            ],
        },
    }


def test_collect_structural_signal_promotes_body_text_when_marker_in_table():
    """Real-world page 15 case from dermatology doc bbd3fd9a: Docling left
    the footnote paragraphs as label='text' + role='body_text', so signals
    1 + 2 don't fire. The structural signal must rescue them by noticing
    the marker is live in a table cell."""
    texts = [
        {"label": "text", "content_role": "body_text",
         "text": "* Ліпідонезалежні дріжджі Malassezia ростуть на середовищах",
         "prov": [{"page_no": 15}]},
        {"label": "text", "content_role": "body_text",
         "text": "**   Деякі штами M. pachydermatis виявили ліпідо-залежні властивості",
         "prov": [{"page_no": 15}]},
    ]
    tables = [_table_with_cell_marker("*"), _table_with_cell_marker("**")]
    out = collect_page_footnotes(texts, page_no=15, tables=tables)
    markers = sorted(m for m, _ in out)
    assert markers == ["*", "**"]


def test_collect_structural_signal_inert_without_tables_kwarg():
    """Backwards compatibility: old callers that don't pass tables= must see
    identical behaviour (label/role-only). Plain body-text paragraphs with
    asterisks stay invisible."""
    texts = [
        {"label": "text", "content_role": "body_text",
         "text": "* would-be footnote", "prov": [{"page_no": 1}]},
    ]
    assert collect_page_footnotes(texts, page_no=1) == []


def test_collect_structural_signal_no_false_positive_when_marker_absent():
    """A body paragraph starting with `*` must NOT be promoted to footnote
    when no table cell on the page actually uses the same marker as an
    anchor. Defends against stylistic asterisks in narrative text."""
    texts = [
        {"label": "text", "content_role": "body_text",
         "text": "* This is a styled list item, not a footnote",
         "prov": [{"page_no": 7}]},
    ]
    # Same-page table but its cell has no asterisk anchor.
    tables = [{
        "prov": [{"page_no": 7}],
        "data": {
            "num_rows": 1, "num_cols": 1,
            "table_cells": [
                {"start_row_offset_idx": 0, "end_row_offset_idx": 1,
                 "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                 "text": "Plain header without marker"},
            ],
        },
    }]
    assert collect_page_footnotes(texts, page_no=7, tables=tables) == []


def test_collect_structural_signal_ignores_tables_on_other_pages():
    """A table on page 7 must not lend its markers to a footnote-shaped
    paragraph on page 8 — markers are page-local."""
    texts = [
        {"label": "text", "content_role": "body_text",
         "text": "* stylistic on p.8", "prov": [{"page_no": 8}]},
    ]
    tables = [_table_with_cell_marker("*", page_no=7)]
    assert collect_page_footnotes(texts, page_no=8, tables=tables) == []


def test_collect_dedups_when_label_and_structural_agree():
    """If a paragraph is BOTH labeled footnote AND its marker appears in a
    table cell, we still emit ONE entry, not duplicates."""
    texts = [
        {"label": "footnote", "content_role": "footnote",
         "text": "* In specialised laboratories only",
         "prov": [{"page_no": 4}]},
    ]
    tables = [_table_with_cell_marker("*", page_no=4)]
    out = collect_page_footnotes(texts, page_no=4, tables=tables)
    assert out == [("*", "In specialised laboratories only")]


# ──────────────── Digit-style numbered footnotes (2026-05-24) ────────────────
#
# Real-world case: ESCCAP-style tables on dog/cat tick-borne agents use
# trailing digits as footnote anchors:
#   cell `Ixodes hexagonus 1` + on-page text `1 Potential competent vector...`
# Mixed inputs make digit unfold dangerous — a stray `5` in `5 mg/kg` must
# NOT be substituted. Both parse_footnote and the unfold engine carry the
# rule: digit must be in *terminal* position (end-of-cell, before
# punctuation, or before a capitalised continuation).


def test_parse_footnote_digit_one():
    assert parse_footnote(
        "1 Potential competent vector but not yet experimentally demonstrated.",
    ) == ("1", "Potential competent vector but not yet experimentally demonstrated.")


def test_parse_footnote_digit_two():
    assert parse_footnote(
        "2 Transmission of Hepatozoon spp. is by ingestion of an infected tick.",
    ) == ("2", "Transmission of Hepatozoon spp. is by ingestion of an infected tick.")


def test_parse_footnote_digit_two_chars():
    assert parse_footnote("12 some description here") == ("12", "some description here")


def test_parse_footnote_rejects_pure_digit():
    """Digit + nothing meaningful → not a footnote."""
    assert parse_footnote("5 ") is None
    assert parse_footnote("12") is None


def test_parse_footnote_rejects_numeric_phrase():
    """`10 5 mg/kg` should NOT be parsed as marker=10, def='5 mg/kg' — def
    body must start with a non-digit so dose-style residue can't slip in."""
    assert parse_footnote("10 5 mg/kg q12h") is None


def test_unfold_digit_at_cell_end():
    """The trailing-digit case from ESCCAP page 7."""
    out = unfold_footnotes(
        "Ixodes hexagonus 1",
        [("1", "Potential competent vector but not yet experimentally demonstrated.")],
    )
    assert out == "Ixodes hexagonus (Potential competent vector but not yet experimentally demonstrated.)"


def test_unfold_digit_before_punctuation():
    """`suspected 3 ,` — digit before comma (whitespace can intervene)."""
    out = unfold_footnotes(
        "Fleas suspected 3 , organism found in Ixodes spp. ticks",
        [("3", "Ticks are not the sole arthropod vectors for these diseases.")],
    )
    assert "Ticks are not the sole arthropod vectors" in out
    assert "suspected 3 ," not in out


def test_unfold_digit_before_capitalised_next_word():
    """`spp., 3 Dermacentor` — digit followed by capitalised next-token."""
    out = unfold_footnotes(
        "Ixodes spp., 3 Dermacentor spp., Haemaphysalis spp.",
        [("3", "Ticks are not the sole arthropod vectors for these diseases.")],
    )
    assert "Ticks are not the sole arthropod vectors" in out
    # The original `3 ` should be consumed (next token still attached).
    assert " 3 Dermacentor" not in out


def test_unfold_digit_does_not_touch_when_marker_absent():
    """First line of defence — if the digit isn't in the per-table footnote
    set, the cell stays untouched. This is the single most important
    invariant for digit-style markers: scoping (FR-QA8 per-table, 2026-05-24)
    is what protects dose cells. Without scoping, ``5`` could come from a
    far-away page-wide pool and clobber every cell on the page."""
    out = unfold_footnotes(
        "Dose: 5 mg/kg q12h PO",
        [("1", "some other footnote")],
    )
    assert out == "Dose: 5 mg/kg q12h PO"


def test_unfold_digit_does_not_eat_range_start():
    r"""`acute (1-3 weeks)` — `1` followed by `-`. Even if `1` is in the
    footnote set (e.g. Table 17 page 38 footnote-1), the digit-range guard
    `(?![-.\d])` keeps the range intact."""
    out = unfold_footnotes(
        "Peracute lethal (3-7 days), acute (1-3 weeks)",
        [("1", "Infection with flaviviruses ...")],
    )
    assert "1-3 weeks" in out
    assert "(Infection with flaviviruses ...)" not in out


def test_unfold_digit_does_not_eat_decimal():
    """`1.5 mg/kg` — `1` followed by `.`, decimal point. Blocked by the
    same digit-range guard."""
    out = unfold_footnotes(
        "Dose 1.5 mg/kg q24h",
        [("1", "some footnote")],
    )
    assert "1.5 mg/kg" in out


def test_unfold_digit_mixed_marker_and_range_in_one_cell():
    """Real ESCCAP page 38 Table 17 row:
        `Peracute lethal (3-7 days), acute (1-3 weeks), chronic subclinical 1
        (months). ... anorexia, 2 ± severe encephalitis: ...`
    The `(1-3 weeks)` is a range — must stay. `subclinical 1 (months)`
    and `anorexia, 2 ± severe` are footnote anchors — must unfold."""
    cell = (
        "Peracute lethal (3-7 days), acute (1-3 weeks), chronic subclinical 1 "
        "(months). Fever, apathy, weakness, anorexia, 2 ± severe encephalitis"
    )
    out = unfold_footnotes(
        cell,
        [
            ("1", "fn-one-def"),
            ("2", "fn-two-def"),
        ],
    )
    # Range start unchanged.
    assert "(1-3 weeks)" in out
    # Range start `3-7` unchanged.
    assert "(3-7 days)" in out
    # `subclinical 1` → unfolded.
    assert "subclinical (fn-one-def) (months)" in out
    # `anorexia, 2` → unfolded.
    assert "anorexia, (fn-two-def)" in out


def test_unfold_digit_documented_limitation_when_marker_collides():
    """Documented contract: when a digit IS in the table's footnote set
    AND the cell uses the same digit as a dose, unfold replaces it. We
    can't distinguish footnote-anchor from dose-magnitude from the parsed
    JSON alone (superscript info is lost). Per-table scoping makes this
    rare in practice: a table whose footnotes are 1/2/3 won't have ``5``
    in the set, so a ``5 mg/kg`` cell stays untouched. If a curator
    encounters this, the workaround is to renumber the table's
    footnotes (1, 2, …) or use punctuation markers."""
    out = unfold_footnotes(
        "Dose: 5 mg/kg q12h PO",
        [("5", "footnote definition")],
    )
    # `5` IS unfolded — this test codifies the current contract.
    assert "(footnote definition)" in out


def test_unfold_digit_two_char_marker_wins_over_one_char():
    """`12` should resolve before `1` consumes the first digit."""
    out = unfold_footnotes(
        "treatment 12",
        [
            ("1", "single-one definition"),
            ("12", "twelve definition"),
        ],
    )
    assert "(twelve definition)" in out
    # No leftover "2" (we replaced the whole "12", not just "1").
    assert "(single-one definition)" not in out


def test_collect_digit_footnotes_via_label_signal():
    """ESCCAP page 7: footnotes are properly labelled, so the structural
    signal isn't even needed — signal 1 (label=footnote) picks them up
    and parse_footnote returns the digit marker."""
    texts = [
        {
            "label": "footnote",
            "text": "1 Potential competent vector but not yet experimentally demonstrated.",
            "prov": [{"page_no": 7}],
        },
        {
            "label": "footnote",
            "text": "2 Transmission via ingestion of an infected tick.",
            "prov": [{"page_no": 7}],
        },
        {
            "label": "footnote",
            "text": "3 Ticks are not the sole arthropod vectors for these diseases.",
            "prov": [{"page_no": 7}],
        },
    ]
    out = collect_page_footnotes(texts, page_no=7)
    markers = sorted(m for m, _ in out)
    assert markers == ["1", "2", "3"]


def test_collect_digit_footnotes_via_structural_signal():
    """If Docling failed to label the footnote, signal 3 still fires when
    the digit appears as a terminal marker in some table cell."""
    texts = [
        {
            "label": "text",
            "content_role": "body_text",
            "text": "1 Potential competent vector but not yet experimentally demonstrated.",
            "prov": [{"page_no": 7}],
        },
    ]
    tables = [
        {
            "prov": [{"page_no": 7}],
            "data": {
                "num_rows": 1,
                "num_cols": 1,
                "table_cells": [
                    {
                        "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                        "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                        "text": "Ixodes hexagonus 1",
                    },
                ],
            },
        },
    ]
    out = collect_page_footnotes(texts, page_no=7, tables=tables)
    assert out == [
        ("1", "Potential competent vector but not yet experimentally demonstrated."),
    ]


def test_render_table_with_digit_footnotes_inline_definitions():
    """End-to-end: a synthetic table with `Ixodes hexagonus 1` in a cell +
    matching footnote → rendered Markdown table has the definition inline."""
    table_data = {
        "num_rows": 2,
        "num_cols": 2,
        "table_cells": [
            {
                "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                "text": "Species", "column_header": True,
            },
            {
                "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                "text": "Vector", "column_header": True,
            },
            {
                "start_row_offset_idx": 1, "end_row_offset_idx": 2,
                "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                "text": "Babesia canis",
            },
            {
                "start_row_offset_idx": 1, "end_row_offset_idx": 2,
                "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                "text": "Ixodes hexagonus 1",
            },
        ],
    }
    out = render_table_to_markdown(
        table_data,
        footnotes=[(
            "1",
            "Potential competent vector but not yet experimentally demonstrated.",
        )],
    )
    assert "Ixodes hexagonus (Potential competent vector but not yet experimentally demonstrated.)" in out
    # No stray digit "1" left as bare marker.
    assert "hexagonus 1" not in out


# ──────────── Per-table footnote scoping (2026-05-24) ────────────────────
#
# Real-world case: ESCCAP dermatology fixture page 38 has TWO tables, each
# with its own `1`/`2` footnotes that point to DIFFERENT definitions.
# Without per-table scoping, the page-level dedup picked one definition
# (whichever came first in the texts pool) and cross-pollinated it into
# the other tables cells, losing the other tables footnotes entirely.


def _parsed_two_tables_page() -> dict:
    """Minimal parsed.json shape with two tables on page 38, each followed
    by its own footnotes 1/2. Reading order is:
        Table 16 caption → Table 16 → fn-1-A → fn-2-A → section header →
        body text → Table 17 caption → Table 17 → fn-1-B → fn-2-B
    """
    return {
        "schema_name": "DoclingDocument",
        "version": "1.0.0",
        "body": {
            "children": [
                {"$ref": "#/texts/0"},  # caption Table 16
                {"$ref": "#/tables/0"},  # Table 16
                {"$ref": "#/texts/1"},  # footnote-1 for Table 16
                {"$ref": "#/texts/2"},  # footnote-2 for Table 16
                {"$ref": "#/texts/3"},  # section_header (separator)
                {"$ref": "#/texts/4"},  # body text
                {"$ref": "#/texts/5"},  # caption Table 17
                {"$ref": "#/tables/1"},  # Table 17
                {"$ref": "#/texts/6"},  # footnote-1 for Table 17
                {"$ref": "#/texts/7"},  # footnote-2 for Table 17
            ]
        },
        "texts": [
            {"self_ref": "#/texts/0", "label": "caption", "text": "Table 16: Distribution",
             "prov": [{"page_no": 38}]},
            {"self_ref": "#/texts/1", "label": "text",
             "text": "1 A virus originating from a British Louping-ill isolate.",
             "prov": [{"page_no": 38}]},
            {"self_ref": "#/texts/2", "label": "text",
             "text": "2 Romania humans 1996-97 Italy horses 1998.",
             "prov": [{"page_no": 38}]},
            {"self_ref": "#/texts/3", "label": "section_header",
             "text": "2.3.1.d. Clinical signs",
             "prov": [{"page_no": 38}]},
            {"self_ref": "#/texts/4", "label": "text",
             "text": "Clinical manifestations are diverse.",
             "prov": [{"page_no": 38}]},
            {"self_ref": "#/texts/5", "label": "caption", "text": "Table 17: Clinical manifestations",
             "prov": [{"page_no": 38}]},
            {"self_ref": "#/texts/6", "label": "text",
             "text": "1 Infection with flaviviruses without apparent disease is common.",
             "prov": [{"page_no": 38}]},
            {"self_ref": "#/texts/7", "label": "list_item",
             "text": "2 In dogs no biphasic course as described in humans.",
             "prov": [{"page_no": 38}]},
        ],
        "tables": [
            {
                "self_ref": "#/tables/0",
                "label": "table",
                "prov": [{"page_no": 38}],
                "captions": [{"$ref": "#/texts/0"}],
                "data": {
                    "num_rows": 2, "num_cols": 2,
                    "table_cells": [
                        {"start_row_offset_idx": 0, "end_row_offset_idx": 1,
                         "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                         "text": "Disease", "column_header": True},
                        {"start_row_offset_idx": 0, "end_row_offset_idx": 1,
                         "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                         "text": "Countries", "column_header": True},
                        {"start_row_offset_idx": 1, "end_row_offset_idx": 2,
                         "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                         "text": "Louping-ill"},
                        {"start_row_offset_idx": 1, "end_row_offset_idx": 2,
                         "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                         "text": "Ireland 1 , UK"},
                    ],
                },
            },
            {
                "self_ref": "#/tables/1",
                "label": "table",
                "prov": [{"page_no": 38}],
                "captions": [{"$ref": "#/texts/5"}],
                "data": {
                    "num_rows": 2, "num_cols": 2,
                    "table_cells": [
                        {"start_row_offset_idx": 0, "end_row_offset_idx": 1,
                         "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                         "text": "Disease", "column_header": True},
                        {"start_row_offset_idx": 0, "end_row_offset_idx": 1,
                         "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                         "text": "Clinical presentation", "column_header": True},
                        {"start_row_offset_idx": 1, "end_row_offset_idx": 2,
                         "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                         "text": "TBE"},
                        {"start_row_offset_idx": 1, "end_row_offset_idx": 2,
                         "start_col_offset_idx": 1, "end_col_offset_idx": 2,
                         "text": "Peracute, chronic subclinical 1 (months), anorexia 2 severe encephalitis"},
                    ],
                },
            },
        ],
        "pictures": [],
        "groups": [],
        "pages": {"38": {"size": {"width": 612, "height": 792}}},
    }


class TestPerTableFootnoteScoping:
    def test_table16_gets_its_own_footnotes(self):
        parsed = _parsed_two_tables_page()
        out = collect_footnotes_for_table(parsed, "#/tables/0")
        assert dict(out) == {
            "1": "A virus originating from a British Louping-ill isolate.",
            "2": "Romania humans 1996-97 Italy horses 1998.",
        }

    def test_table17_gets_its_own_footnotes(self):
        parsed = _parsed_two_tables_page()
        out = collect_footnotes_for_table(parsed, "#/tables/1")
        assert dict(out) == {
            "1": "Infection with flaviviruses without apparent disease is common.",
            "2": "In dogs no biphasic course as described in humans.",
        }

    def test_section_header_closes_table16_scope(self):
        """Table 16 scope must NOT bleed past `2.3.1.d. Clinical signs`
        and pick up Table 17 footnotes."""
        parsed = _parsed_two_tables_page()
        out = collect_footnotes_for_table(parsed, "#/tables/0")
        # Must NOT include Table 17 definitions.
        for _m, d in out:
            assert "flaviviruses" not in d
            assert "biphasic course" not in d

    def test_next_table_closes_previous_table_scope(self):
        """Even without a section_header separator, the next tables presence
        ends the previous tables footnote scope."""
        parsed = _parsed_two_tables_page()
        # Drop the section_header and body text — make Table 17 follow Table
        # 16 directly. Table 16 must still NOT pick up Table 17 footnotes.
        parsed["body"]["children"] = [
            {"$ref": "#/texts/0"},
            {"$ref": "#/tables/0"},
            {"$ref": "#/texts/1"},
            {"$ref": "#/texts/2"},
            {"$ref": "#/texts/5"},
            {"$ref": "#/tables/1"},
            {"$ref": "#/texts/6"},
            {"$ref": "#/texts/7"},
        ]
        out16 = collect_footnotes_for_table(parsed, "#/tables/0")
        out17 = collect_footnotes_for_table(parsed, "#/tables/1")
        assert dict(out16) == {
            "1": "A virus originating from a British Louping-ill isolate.",
            "2": "Romania humans 1996-97 Italy horses 1998.",
        }
        assert dict(out17) == {
            "1": "Infection with flaviviruses without apparent disease is common.",
            "2": "In dogs no biphasic course as described in humans.",
        }

    def test_unknown_table_ref_returns_empty(self):
        parsed = _parsed_two_tables_page()
        assert collect_footnotes_for_table(parsed, "#/tables/999") == []

    def test_paren_enumeration_not_unfolded_M2(self):
        """M2 fix (2026-05-24 review): the digit-pattern lookbehind blocks
        `(1)` / `[2]` enumeration shapes from being treated as marker hits
        even when the digit is in the footnote set. Previously the lookahead
        guard `(?![-.\\d])` handled `(1-3 weeks)` and `1.5 mg/kg` but missed
        `(1) Group A`."""
        for cell, label in [
            ("Group (1) — wild dogs", "paren enumeration"),
            ("See [2] for details", "bracketed enumeration"),
            ("Step (1) acute, (2) chronic", "mixed paren enumeration"),
        ]:
            out = unfold_footnotes(
                cell,
                [("1", "fn-one"), ("2", "fn-two")],
            )
            assert out == cell, f"{label}: expected no unfold, got {out!r}"


    def test_iter_page_footnote_items_dedup_by_marker_true(self):
        """C2 unification (2026-05-24 review): the internal iterator uses
        dedup_by_marker as a kwarg. Default True keeps the page-wide
        first-occurrence-wins semantics that `collect_page_footnotes` relies
        on."""
        from vetdoc.infrastructure.parsers.table_render import (
            _iter_page_footnote_items,
        )
        texts = [
            {"label": "footnote", "text": "1 first def",
             "self_ref": "#/texts/0", "prov": [{"page_no": 7}]},
            {"label": "footnote", "text": "1 second def with same marker",
             "self_ref": "#/texts/1", "prov": [{"page_no": 7}]},
        ]
        out = list(_iter_page_footnote_items(texts, 7))
        assert len(out) == 1
        assert out[0][1] == "1"
        assert out[0][2] == "first def"


    def test_iter_page_footnote_items_dedup_by_marker_false(self):
        """C2: dedup_by_marker=False emits EVERY footnote-shaped item even
        when markers collide. This is what `collect_page_footnote_refs`
        relies on so the chunker can skip every footnote source ref."""
        from vetdoc.infrastructure.parsers.table_render import (
            _iter_page_footnote_items,
        )
        texts = [
            {"label": "footnote", "text": "1 first def",
             "self_ref": "#/texts/0", "prov": [{"page_no": 7}]},
            {"label": "footnote", "text": "1 second def",
             "self_ref": "#/texts/1", "prov": [{"page_no": 7}]},
        ]
        out = list(_iter_page_footnote_items(texts, 7, dedup_by_marker=False))
        assert len(out) == 2
        refs = sorted(r for r, _m, _d in out)
        assert refs == ["#/texts/0", "#/texts/1"]


    def test_render_uses_correct_scoped_footnotes_for_each_table(self):
        """End-to-end: each tables Markdown render carries only its own
        definitions in the unfold."""
        parsed = _parsed_two_tables_page()

        fn16 = collect_footnotes_for_table(parsed, "#/tables/0")
        md16 = render_table_to_markdown(
            parsed["tables"][0]["data"], footnotes=fn16,
        )
        assert "British Louping-ill" in md16
        assert "flaviviruses" not in md16

        fn17 = collect_footnotes_for_table(parsed, "#/tables/1")
        md17 = render_table_to_markdown(
            parsed["tables"][1]["data"], footnotes=fn17,
        )
        assert "flaviviruses" in md17
        assert "biphasic course" in md17
        assert "British Louping-ill" not in md17



class TestPageSpanningTableFootnotes:
    """M1 (2026-05-24 review): a table whose `prov` lists multiple pages
    has footnotes that may live on a later page than the table's first.
    `collect_footnotes_for_table` must scan EVERY prov page in order."""

    def _parsed_page_spanning(self) -> dict:
        return {
            "schema_name": "DoclingDocument",
            "version": "1.0.0",
            "body": {
                "children": [
                    {"$ref": "#/texts/0"},   # caption page 5
                    {"$ref": "#/tables/0"},  # table page 5 (also lists prov 6)
                    {"$ref": "#/texts/1"},   # footnote-1 page 6 (after table continues)
                    {"$ref": "#/texts/2"},   # footnote-2 page 6
                ]
            },
            "texts": [
                {"self_ref": "#/texts/0", "label": "caption", "text": "Big Table",
                 "prov": [{"page_no": 5}]},
                {"self_ref": "#/texts/1", "label": "footnote",
                 "text": "1 First definition that lives on page 6",
                 "prov": [{"page_no": 6}]},
                {"self_ref": "#/texts/2", "label": "footnote",
                 "text": "2 Second definition on page 6",
                 "prov": [{"page_no": 6}]},
            ],
            "tables": [
                {
                    "self_ref": "#/tables/0",
                    "label": "table",
                    "prov": [{"page_no": 5}, {"page_no": 6}],  # page-spanning
                    "captions": [{"$ref": "#/texts/0"}],
                    "data": {
                        "num_rows": 2, "num_cols": 1,
                        "table_cells": [
                            {"start_row_offset_idx": 0, "end_row_offset_idx": 1,
                             "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                             "text": "Header"},
                            {"start_row_offset_idx": 1, "end_row_offset_idx": 2,
                             "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                             "text": "Cell ends with 1, then 2"},
                        ],
                    },
                },
            ],
            "pictures": [], "groups": [],
            "pages": {"5": {"size": {"width": 612, "height": 792}},
                      "6": {"size": {"width": 612, "height": 792}}},
        }

    def test_footnotes_collected_across_table_prov_pages(self):
        parsed = self._parsed_page_spanning()
        out = collect_footnotes_for_table(parsed, "#/tables/0")
        markers = sorted(m for m, _ in out)
        assert markers == ["1", "2"]
        assert dict(out) == {
            "1": "First definition that lives on page 6",
            "2": "Second definition on page 6",
        }


class TestCollectorPagesSeqParam:
    """C3 (2026-05-24 review): callers that already have a `walk_pages`
    result should be able to pass it to `collect_footnotes_for_table` so
    the function doesn't re-walk the doc body for every table."""

    def test_pages_seq_param_avoids_rewalk(self):
        """Smoke: passing pages_seq produces the same result as not passing.
        We can't directly observe internal walk_pages calls without monkey-
        patching; the contract is "same output, no extra IO"."""
        from vetdoc.infrastructure.parsers.document_walker import walk_pages

        parsed = {
            "schema_name": "DoclingDocument",
            "version": "1.0.0",
            "body": {"children": [
                {"$ref": "#/tables/0"},
                {"$ref": "#/texts/0"},
            ]},
            "texts": [
                {"self_ref": "#/texts/0", "label": "footnote",
                 "text": "* foo", "prov": [{"page_no": 1}]},
            ],
            "tables": [{
                "self_ref": "#/tables/0", "label": "table",
                "prov": [{"page_no": 1}],
                "captions": [],
                "data": {
                    "num_rows": 1, "num_cols": 1,
                    "table_cells": [{
                        "start_row_offset_idx": 0, "end_row_offset_idx": 1,
                        "start_col_offset_idx": 0, "end_col_offset_idx": 1,
                        "text": "Cell*",
                    }],
                },
            }],
            "pictures": [], "groups": [],
            "pages": {"1": {"size": {"width": 612, "height": 792}}},
        }
        cached = walk_pages(parsed)
        a = collect_footnotes_for_table(parsed, "#/tables/0")
        b = collect_footnotes_for_table(parsed, "#/tables/0", pages_seq=cached)
        assert a == b == [("*", "foo")]
