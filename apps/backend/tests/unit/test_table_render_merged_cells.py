"""Regression tests for merged-cell rendering in render_table_to_markdown.

Triggered by ESCCAP "Worm species × period × distribution" tables (doc
c8333f56, page 12): category sub-header rows like "Tapeworms" or
"Intestinal worms" sit in ONE merged cell spanning all columns. The old
renderer duplicated the text into every column of the span, turning a
single category label into the 6× repeated row:

    | Tapeworms | Tapeworms | Tapeworms | Tapeworms | Tapeworms | Tapeworms |

That over-weighted the word in the chunk embedding by 6× and skewed
vector-search ranking — a query "tapeworm life cycle" disproportionately
matched the table chunk over the actual life-cycle text elsewhere in the
book. Fix: write the text only in the top-left position of the cell's
span and leave the rest of the spanned grid empty. GFM accepts empty
cells inside a row.
"""

from __future__ import annotations

from vetdoc.infrastructure.parsers.table_render import render_table_to_markdown


def _cell(text: str, *, r: int, c: int, rspan: int = 1, cspan: int = 1,
          col_header: bool = False) -> dict:
    return {
        "text": text,
        "start_row_offset_idx": r,
        "end_row_offset_idx": r + rspan,
        "start_col_offset_idx": c,
        "end_col_offset_idx": c + cspan,
        "column_header": col_header,
    }


def test_horizontal_merge_category_header_appears_once():
    """The ESCCAP "Tapeworms" sub-header case — one merged cell across all
    6 columns. Must render as `| Tapeworms | | | | | |`, not the 6×
    repetition that the old renderer produced."""
    table = {
        "num_rows": 3,
        "num_cols": 6,
        "table_cells": [
            # Header row
            _cell("Species",       r=0, c=0, col_header=True),
            _cell("Pre-patent",    r=0, c=1, col_header=True),
            _cell("Patent",        r=0, c=2, col_header=True),
            _cell("Infection",     r=0, c=3, col_header=True),
            _cell("Distribution",  r=0, c=4, col_header=True),
            _cell("Hosts",         r=0, c=5, col_header=True),
            # Merged sub-header row spanning all 6 columns.
            _cell("Tapeworms", r=1, c=0, cspan=6),
            # Body row
            _cell("Taenia spp.",     r=2, c=0),
            _cell("4-10 weeks",      r=2, c=1),
            _cell("Months to years", r=2, c=2),
            _cell("Larval ingestion",r=2, c=3),
            _cell("Everywhere",      r=2, c=4),
            _cell("Dogs, foxes",     r=2, c=5),
        ],
    }
    out = render_table_to_markdown(table)
    # The category label appears exactly ONCE in the rendered output.
    assert out.count("Tapeworms") == 1, f"Tapeworms repeated in: {out}"
    # The row with the category contains a single "Tapeworms" followed by
    # empty cells — must still be a valid 6-column row (7 pipes).
    tapeworms_line = next(ln for ln in out.splitlines() if "Tapeworms" in ln)
    assert tapeworms_line.count("|") == 7, f"row mangled: {tapeworms_line!r}"
    # And the empty cells should look like `| |` not `| Tapeworms |`.
    assert "| Tapeworms |  |  |  |  |  |" in out


def test_vertical_merge_renders_once_in_top_cell():
    """A cell merged across multiple rows (typical of "Echinococcus
    granulosus complex" spanning both `complex` and the strain sub-row)
    must put text only in the topmost row's cell."""
    table = {
        "num_rows": 3,
        "num_cols": 2,
        "table_cells": [
            _cell("Species", r=0, c=0, col_header=True),
            _cell("Notes",   r=0, c=1, col_header=True),
            # Species name spans rows 1 and 2 in column 0
            _cell("E. granulosus", r=1, c=0, rspan=2),
            _cell("45 days",       r=1, c=1),
            _cell("strains: cattle, horse, sheep", r=2, c=1),
        ],
    }
    out = render_table_to_markdown(table)
    # Species appears once, not duplicated into the second body row.
    assert out.count("E. granulosus") == 1, f"vertical merge duped: {out}"
    lines = out.splitlines()
    # 4 lines: header, separator, 2 body rows.
    assert len(lines) == 4
    # Second body row's first cell should be empty (the vertical merge
    # continuation), not a copy of "E. granulosus".
    assert "|  | strains: cattle, horse, sheep |" in out


def test_unmerged_table_unchanged():
    """Regular tables (every cell its own r/c) must render byte-identical
    to the previous behavior — this is the baseline we shouldn't drift."""
    table = {
        "num_rows": 2,
        "num_cols": 3,
        "table_cells": [
            _cell("a", r=0, c=0, col_header=True),
            _cell("b", r=0, c=1, col_header=True),
            _cell("c", r=0, c=2, col_header=True),
            _cell("1", r=1, c=0),
            _cell("2", r=1, c=1),
            _cell("3", r=1, c=2),
        ],
    }
    out = render_table_to_markdown(table)
    assert out == (
        "| a | b | c |\n"
        "| --- | --- | --- |\n"
        "| 1 | 2 | 3 |"
    )


def test_mixed_merged_and_normal_rows():
    """Real ESCCAP table layout — header row + merged category + normal
    body rows. Verify the category appears once, body rows are intact, and
    no column count drift."""
    table = {
        "num_rows": 4,
        "num_cols": 4,
        "table_cells": [
            # Header
            _cell("Worm",      r=0, c=0, col_header=True),
            _cell("Pre-pat",   r=0, c=1, col_header=True),
            _cell("Patent",    r=0, c=2, col_header=True),
            _cell("Hosts",     r=0, c=3, col_header=True),
            # Category merge
            _cell("Tapeworms", r=1, c=0, cspan=4),
            # Body
            _cell("Taenia",        r=2, c=0),
            _cell("4-10 weeks",    r=2, c=1),
            _cell("Months-years",  r=2, c=2),
            _cell("Dogs",          r=2, c=3),
            _cell("Dipylidium",    r=3, c=0),
            _cell("3 weeks",       r=3, c=1),
            _cell("Several months",r=3, c=2),
            _cell("Cats",          r=3, c=3),
        ],
    }
    out = render_table_to_markdown(table)
    assert out.count("Tapeworms") == 1
    assert out.count("Taenia") == 1
    assert out.count("Dipylidium") == 1
    # Every row keeps the right column count.
    for line in out.splitlines():
        if line.strip():
            assert line.count("|") == 5, f"col count drift: {line!r}"


def test_two_horizontal_merges_in_same_row_split_correctly():
    """Edge case: two separate merged groups within one row (e.g. row that
    splits 6 columns into "Group A (cols 0-2)" + "Group B (cols 3-5)").
    Each group's label should appear once, in its own top-left."""
    table = {
        "num_rows": 2,
        "num_cols": 6,
        "table_cells": [
            _cell("Group A", r=0, c=0, cspan=3, col_header=True),
            _cell("Group B", r=0, c=3, cspan=3, col_header=True),
            _cell("a", r=1, c=0),
            _cell("b", r=1, c=1),
            _cell("c", r=1, c=2),
            _cell("d", r=1, c=3),
            _cell("e", r=1, c=4),
            _cell("f", r=1, c=5),
        ],
    }
    out = render_table_to_markdown(table)
    assert out.count("Group A") == 1
    assert out.count("Group B") == 1
    # Header row must keep 7 pipes for 6 columns.
    header = out.splitlines()[0]
    assert header.count("|") == 7
    # And the two labels sit in their respective positions, the rest empty.
    assert "| Group A |  |  | Group B |  |  |" in out
