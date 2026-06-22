#!/usr/bin/env python3
"""Generate test/vetdoc_meta_fixture.pdf — synthetic vet article with the full
spectrum of META content the classifier must filter:

  Page 1 — title page: title, authors with affiliations, abstract
  Page 2 — Table of Contents (dotted leader rows)
  Page 3 — body text (one informational section)
  Page 4 — body text continued + "Acknowledgements" heading
  Page 5 — "References" heading + bibliographic entries

Each page has:
  • a repeated header   "Journal of Veterinary Test Practice • © 2026 VTP"
  • a repeated footer   "[page N]"
  • a watermark line    "17485827, 0, Downloaded from https://example.com/..."
  • a legal line        "See the Terms and Conditions ... Creative Commons License"

That gives every classifier branch a real input to chew on.
"""

from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    PageBreak,
)


OUT = Path(__file__).parent / "vetdoc_meta_fixture.pdf"

styles = getSampleStyleSheet()
header_style = ParagraphStyle(
    "header", parent=styles["Normal"],
    fontSize=8, textColor="grey", alignment=1,
)
footer_style = ParagraphStyle(
    "footer", parent=styles["Normal"],
    fontSize=8, textColor="grey", alignment=1,
)
watermark_style = ParagraphStyle(
    "watermark", parent=styles["Normal"],
    fontSize=7, textColor="lightgrey",
)
legal_style = ParagraphStyle(
    "legal", parent=styles["Normal"],
    fontSize=7, textColor="lightgrey",
)


def header_footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillGray(0.5)
    # Header — same on every page (triggers detect_repeated_headers).
    canvas.drawCentredString(
        letter[0] / 2, letter[1] - 0.4 * inch,
        "Journal of Veterinary Test Practice • © 2026 VTP",
    )
    # Footer page number.
    canvas.drawCentredString(
        letter[0] / 2, 0.3 * inch, f"{doc.page}",
    )
    # Watermark on the side margin (Wiley-style download notice).
    canvas.saveState()
    canvas.translate(0.3 * inch, 1.5 * inch)
    canvas.rotate(90)
    canvas.setFont("Helvetica", 6)
    canvas.setFillGray(0.7)
    canvas.drawString(
        0, 0,
        "17485827, 0, Downloaded from https://example.com/doi/10.1234/test "
        "by ResearchUser, Wiley Online Library on [10/05/2026]. See the Terms "
        "and Conditions (https://example.com/terms) on Wiley Online Library "
        "for rules of use; OA articles are governed by the applicable Creative "
        "Commons License",
    )
    canvas.restoreState()
    canvas.restoreState()


def main():
    doc = SimpleDocTemplate(
        str(OUT), pagesize=letter,
        topMargin=0.8 * inch, bottomMargin=0.6 * inch,
        leftMargin=1.0 * inch, rightMargin=0.6 * inch,
    )

    story = []

    # ── Page 1: title page ────────────────────────────────────────────────
    story.append(Paragraph(
        "Test Article: Antimicrobial Therapy in Companion Animals",
        styles["Title"],
    ))
    story.append(Spacer(1, 12))
    story.append(Paragraph(
        "Jane T. Author<sup>1†</sup>, John Q. Coauthor<sup>2</sup>",
        styles["Normal"],
    ))
    story.append(Paragraph(
        "<sup>1</sup>Department of Veterinary Medicine, Test University, "
        "United Kingdom. <sup>2</sup>School of Veterinary Studies, "
        "Example College, USA.",
        styles["Italic"],
    ))
    story.append(Paragraph(
        "<sup>†</sup>Corresponding author. ORCID 0000-0001-2345-6789. "
        "Email: jane.author@example.edu",
        styles["Italic"],
    ))
    story.append(Spacer(1, 12))
    story.append(Paragraph("Abstract", styles["Heading2"]))
    story.append(Paragraph(
        "This synthetic article exists for QA testing of the VetDoc "
        "content-classifier. The only genuinely informational sentence "
        "on this page is the one you are reading right now, which mentions "
        "amoxicillin dosing in cats at 10-20 mg/kg every 12 hours.",
        styles["Normal"],
    ))
    story.append(Spacer(1, 12))
    story.append(Paragraph(
        "Submission received: 20 February 2026 / Revised: 21 March 2026 / "
        "Accepted: 1 April 2026 / Published online: 10 May 2026. "
        "https://doi.org/10.1234/vtp.2026.001",
        styles["Italic"],
    ))
    story.append(PageBreak())

    # ── Page 2: Table of Contents ─────────────────────────────────────────
    story.append(Paragraph("Contents", styles["Heading1"]))
    toc_lines = [
        "Abstract.....................................1",
        "Introduction................................3",
        "Antimicrobial Therapy.................3",
        "Acknowledgements....................4",
        "References.................................5",
    ]
    for line in toc_lines:
        story.append(Paragraph(line, styles["Normal"]))
    story.append(PageBreak())

    # ── Page 3: body content (informational) ──────────────────────────────
    story.append(Paragraph("Introduction", styles["Heading1"]))
    story.append(Paragraph(
        "Antimicrobial stewardship is critical in small-animal practice. "
        "Inappropriate use of beta-lactam antibiotics drives the emergence "
        "of resistant bacterial strains in companion animals.",
        styles["Normal"],
    ))
    story.append(Paragraph("Antimicrobial Therapy", styles["Heading2"]))
    story.append(Paragraph(
        "First-line therapy for uncomplicated feline urinary tract infection "
        "is amoxicillin at 10-20 mg/kg orally every 12 hours for 7 to 10 days. "
        "Higher doses (25 mg/kg) are appropriate for deep pyoderma in dogs.",
        styles["Normal"],
    ))
    story.append(Paragraph(
        "Co-amoxiclav (amoxicillin/clavulanic acid) is preferred when "
        "beta-lactamase producing organisms are suspected, particularly in "
        "respiratory and skin infections.",
        styles["Normal"],
    ))
    story.append(PageBreak())

    # ── Page 4: more body + Acknowledgements ──────────────────────────────
    story.append(Paragraph("Discussion", styles["Heading2"]))
    story.append(Paragraph(
        "The choice between amoxicillin monotherapy and co-amoxiclav should "
        "be guided by culture and sensitivity results whenever feasible. "
        "Empirical therapy for cats with FLUTD typically uses amoxicillin "
        "as a first-line agent.",
        styles["Normal"],
    ))
    story.append(Spacer(1, 18))
    story.append(Paragraph("Acknowledgements", styles["Heading1"]))
    story.append(Paragraph(
        "The authors thank the Test Veterinary Foundation for funding this "
        "synthetic study and the Example University Library for providing "
        "access to legacy formularies.",
        styles["Normal"],
    ))
    story.append(Paragraph(
        "Conflict of Interest: Jane T. Author has previously received "
        "consulting fees from Example Pharma. John Q. Coauthor declares no "
        "conflict of interest.",
        styles["Normal"],
    ))
    story.append(Paragraph(
        "Author Contributions: Jane T. Author: Conceptualization (lead), "
        "Writing original draft (lead). John Q. Coauthor: Review and "
        "editing (equal).",
        styles["Normal"],
    ))
    story.append(PageBreak())

    # ── Page 5: References ────────────────────────────────────────────────
    story.append(Paragraph("References", styles["Heading1"]))
    refs = [
        "Smith, A.B., Johnson, C.D. & Williams, E.F. (2023) Amoxicillin "
        "pharmacokinetics in domestic cats. Journal of Veterinary "
        "Pharmacology and Therapeutics, 46, 123-135.",
        "Brown, G.H. (2022) Beta-lactam antibiotics in small-animal "
        "practice. Wiley Veterinary Science, New York. 412 pp.",
        "Lee, K. & Patel, S. (2024) Resistance patterns in feline UTI "
        "isolates: a 5-year retrospective. Veterinary Microbiology, 270, "
        "109876. doi: 10.1016/j.vetmic.2024.109876.",
        "World Small Animal Veterinary Association (2024) Vaccination "
        "Guidelines. Available from: https://wsava.org/guidelines "
        "[Accessed 1 May 2026].",
        "Murphy, T.J. (2021) Companion animal formulary, 11th ed. Example "
        "Press, London. ISBN 978-0-00-000000-0.",
    ]
    for r in refs:
        story.append(Paragraph(r, styles["Normal"]))
        story.append(Spacer(1, 6))

    doc.build(story, onFirstPage=header_footer, onLaterPages=header_footer)
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes, {doc.page} pages)")


if __name__ == "__main__":
    main()
