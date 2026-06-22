#!/usr/bin/env python3
"""Generate test/vetdoc_orphan_heading_fixture.pdf — a document whose section
heading is rendered with a stylized layout (large coloured text + decorative
underline) that Docling sometimes leaves OUT of body.children, classifying it
as a "loose" text item in the texts pool.

Without orphan recovery via bbox insertion, that heading vanishes from both
the parsed view and the chunks. With recovery, it slots in at the top of
the page where its bbox.t says it belongs.

Cannot 100% reproduce Docling's "orphan" decision deterministically with
reportlab — but a large coloured heading reliably triggers the case in
practice (verified against the user's Ukrainian dermatology PDF). For a
hard regression we additionally include a real-world fixture
`vetdoc_test_amoxicillin.pdf` smoke that asserts NO orphan headings on
healthy docs.
"""

from pathlib import Path
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    PageBreak,
)


OUT = Path(__file__).parent / "vetdoc_orphan_heading_fixture.pdf"

styles = getSampleStyleSheet()
big_red_heading = ParagraphStyle(
    "bigRed",
    parent=styles["Heading1"],
    fontSize=28,
    textColor=HexColor("#B22222"),
    spaceAfter=18,
)


def main():
    doc = SimpleDocTemplate(
        str(OUT), pagesize=letter,
        topMargin=0.7 * inch, bottomMargin=0.7 * inch,
        leftMargin=0.9 * inch, rightMargin=0.9 * inch,
    )
    story = []

    # Page 1: filler so page 2 has its own heading at the top.
    story.append(Paragraph("Cover Page", styles["Title"]))
    story.append(Spacer(1, 12))
    story.append(Paragraph(
        "This page exists only to push the stylized heading on page 2 to "
        "the top of that page so the orphan-recovery test has a deterministic "
        "target.",
        styles["Normal"],
    ))
    story.append(PageBreak())

    # Page 2: a big coloured heading + body content
    story.append(Paragraph("ВСТУП", big_red_heading))
    story.append(Paragraph(
        "Дерматофітози, отити і дерматити, спричинені дріжджами Malassezia, "
        "представляють групу захворювань шкіри домашніх тварин. Дані "
        "рекомендації призначені для практикуючих ветеринарних лікарів.",
        styles["Normal"],
    ))
    story.append(Paragraph(
        "Дерматофіти важливі через свій зоонозний потенціал та увагу "
        "власників домашніх тварин до здоров'я шкіри своїх вихованців.",
        styles["Normal"],
    ))

    doc.build(story)
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes, {doc.page} pages)")


if __name__ == "__main__":
    main()
