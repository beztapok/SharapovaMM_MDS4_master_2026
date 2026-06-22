#!/usr/bin/env python3
"""Generate test/vetdoc_groups_fixture.pdf — a multi-page article whose
first page hosts a bullet list that overflows onto page 2.

Docling represents the bullet list as a `groups[N]` (label="list") whose
children are the individual `list_item` text refs. The body.children
references the GROUP, not the individual items — so the items become
"orphans" if our iterator doesn't recurse into groups.

This fixture is the regression seed: page 2 must surface BOTH the list
continuation (orphans recovered from the group) AND the next section
heading after them.
"""

from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    PageBreak,
    ListFlowable,
    ListItem,
)


OUT = Path(__file__).parent / "vetdoc_groups_fixture.pdf"

styles = getSampleStyleSheet()


def main():
    doc = SimpleDocTemplate(
        str(OUT), pagesize=letter,
        topMargin=0.8 * inch, bottomMargin=0.8 * inch,
        leftMargin=0.9 * inch, rightMargin=0.9 * inch,
    )

    story = []
    story.append(Paragraph("Vaccination Guidelines — Test Article", styles["Title"]))
    story.append(Spacer(1, 12))

    story.append(Paragraph("Updates in this revision", styles["Heading1"]))
    story.append(Paragraph(
        "The following structural changes were made in the current revision "
        "of these guidelines, mirroring real WSAVA practice. The bulleted "
        "list deliberately spans the page break so we can verify that the "
        "Docling group recursion in our parser exposes every list item.",
        styles["Normal"],
    ))

    bullets = [
        "Deletion of the previously included section on passive immunisation "
        "so as to sharpen focus on the active immunisation programme.",
        "Inclusion of many new references and removal of some older references.",
        "Discontinuation of the use of evidence-base notations EB1 to EB4.",
        "Further discussion of the recommendation to vaccinate puppies and "
        "kittens with selected core vaccines later than was previously advised.",
        "Inclusion of some information about vaccines released since the last "
        "version of these guidelines.",
        "Further consideration of anatomical sites for vaccination of cats.",
        "A new list of frequently asked questions (FAQs).",
    ]
    story.append(ListFlowable(
        [ListItem(Paragraph(b, styles["Normal"]), leftIndent=20) for b in bullets],
        bulletType="bullet",
        leftIndent=20,
    ))

    # Force the section heading onto page 2 — the bullets above will partly
    # spill there, then this heading and its body land below them.
    story.append(PageBreak())
    story.append(Paragraph("THE PURPOSE OF VACCINATION GUIDELINES", styles["Heading1"]))
    story.append(Paragraph(
        "These guidelines are intended to provide veterinary practices with "
        "broad, up-to-date, scientifically supported advice about vaccination "
        "of dogs and cats. Amoxicillin at 10-20 mg/kg PO q12h is mentioned "
        "here purely so the chunker has a body-text fragment to keep.",
        styles["Normal"],
    ))

    doc.build(story)
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes, {doc.page} pages)")


if __name__ == "__main__":
    main()
