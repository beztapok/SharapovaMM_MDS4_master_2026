"""Use cases for Parse QA Gate (plan §4 + §5.5).

submit_page_review: idempotent reviewer action; flips Document into PARSE_REVIEWING.
approve_parsing: the GATE — moves Document to PARSE_APPROVED, but only when
all three invariants from §0.4.1 hold:

  1. document.status ∈ {PARSED, PARSE_REVIEWING}
  2. every parse_pages.status='error' has a reviewer_note (operator saw it)
  3. no parse_pages.status='rejected' (operator marked the doc unusable)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc.infrastructure.db.models import DocumentORM, ParsePageORM


class GateError(Exception):
    """Raised when approve_parsing invariants are violated.

    Translated to HTTP 409 by the API layer; carries the structured payload
    so the UI can show "Cannot approve: pages X, Y need a note."
    """

    def __init__(
        self,
        detail: str,
        blocking_pages: list[int] | None = None,
        rejected_pages: list[int] | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.blocking_pages = blocking_pages or []
        self.rejected_pages = rejected_pages or []


@dataclass
class PageReviewInput:
    document_id: UUID
    page_number: int
    status: str  # "approved" | "rejected" | "warning"
    reviewer_note: str | None


async def submit_page_review(
    session: AsyncSession, payload: PageReviewInput
) -> ParsePageORM:
    if payload.status == "rejected" and not (payload.reviewer_note and payload.reviewer_note.strip()):
        raise GateError(
            detail="reviewer_note is required when rejecting a page"
        )

    page = await session.scalar(
        select(ParsePageORM).where(
            ParsePageORM.document_id == payload.document_id,
            ParsePageORM.page_number == payload.page_number,
        )
    )
    if page is None:
        raise GateError(
            detail=f"Page {payload.page_number} not found for document {payload.document_id}"
        )

    page.status = payload.status
    page.reviewer_note = (payload.reviewer_note or None) and payload.reviewer_note.strip()
    page.reviewed_at = datetime.now(timezone.utc)
    await session.flush()

    # Side effect: open the review state on the document if still in PARSED.
    doc = await session.get(DocumentORM, payload.document_id)
    if doc is not None and doc.status == "parsed":
        doc.status = "parse_reviewing"
        await session.flush()

    return page


async def approve_parsing(session: AsyncSession, document_id: UUID) -> DocumentORM:
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise GateError(detail=f"Document {document_id} not found")

    # Invariant 1
    if doc.status not in ("parsed", "parse_reviewing"):
        raise GateError(
            detail=f"Cannot approve: document status is '{doc.status}', "
                   f"expected 'parsed' or 'parse_reviewing'"
        )

    pages = (
        await session.scalars(
            select(ParsePageORM).where(ParsePageORM.document_id == document_id)
        )
    ).all()

    # Invariant 3 — rejected first; rejected = unusable, not just unreviewed.
    rejected = sorted(p.page_number for p in pages if p.status == "rejected")
    if rejected:
        raise GateError(
            detail=f"Cannot approve: {len(rejected)} page(s) rejected. "
                   "Re-parse or remove document.",
            rejected_pages=rejected,
        )

    # Invariant 2 — every error page needs a reviewer_note (the operator
    # consciously decided to keep the document despite an automatic error).
    blocking = sorted(
        p.page_number for p in pages
        if p.status == "error" and not (p.reviewer_note and p.reviewer_note.strip())
    )
    if blocking:
        raise GateError(
            detail=f"Cannot approve: {len(blocking)} error page(s) lack reviewer_note",
            blocking_pages=blocking,
        )

    doc.status = "parse_approved"
    await session.flush()
    return doc


def gate_summary(pages: list[ParsePageORM]) -> dict:
    """Compute can_approve flag + blocking lists for /parse-report response.

    Pure function — does not require a session, used by GET /parse-report.
    """
    rejected = sorted(p.page_number for p in pages if p.status == "rejected")
    blocking = sorted(
        p.page_number for p in pages
        if p.status == "error" and not (p.reviewer_note and p.reviewer_note.strip())
    )
    can_approve = not rejected and not blocking
    if not can_approve:
        if rejected:
            reason = f"{len(rejected)} page(s) rejected"
        else:
            reason = f"{len(blocking)} error page(s) lack reviewer_note"
    else:
        reason = None
    return {
        "can_approve": can_approve,
        "reason": reason,
        "blocking_pages": blocking,
        "rejected_pages": rejected,
    }
