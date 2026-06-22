"""Parse Review API — plan §5.5.

Endpoints:
  GET    /pages                        list QA-status of pages
  GET    /pages/{n}/image              PNG render of original page
  GET    /pages/{n}/parsed             markdown + element list
  POST   /pages/{n}/review             reviewer decision per page
  GET    /parse-report                 aggregate report + gate
  POST   /approve-parsing              the GATE
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import io as _io

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy import select

from vetdoc.api.deps import SessionDep
from vetdoc.application.review_parsing import (
    GateError,
    PageReviewInput,
    approve_parsing,
    gate_summary,
    submit_page_review,
)
from vetdoc.config import get_settings
from vetdoc.infrastructure.db.models import (
    DocumentORM,
    ParsePageORM,
    ParseReportORM,
)
from vetdoc.infrastructure.parsers.document_walker import walk_pages
from vetdoc.infrastructure.parsers.page_renderer import page_image_path
from vetdoc.infrastructure.parsers.table_render import (
    collect_footnotes_for_table,
    render_table_to_markdown,
)
from vetdoc.infrastructure.vlm.image_crop import CropError, crop_bbox
from vetdoc.schemas.parse_review import (
    ApproveParsingResponse,
    PageReviewRequest,
    PageReviewResponse,
    ParsePageRead,
    ParsePagesList,
    ParsedPageContent,
    ParseReportGate,
    ParseReportRead,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents/{document_id}", tags=["parse-review"])


def _build_text_to_list_group_map(parsed_data: dict) -> dict[str, str]:
    """Map text-item ``self_ref`` → ``group.self_ref`` for items that live
    inside a Docling group with ``label="list"``.

    Used by ``build_page_view`` so the frontend can render consecutive
    list_items as a single GroupCard with a shared Include/Exclude toggle
    and group-level type override. Docling already groups bullets together
    in ``groups[N].children`` — we just expose that association to the
    UI; walker recurses into groups for reading order but doesn't carry
    parent context.
    """
    out: dict[str, str] = {}
    for group in (parsed_data.get("groups") or []):
        if (group.get("label") or "").lower() != "list":
            continue
        group_ref = group.get("self_ref") or ""
        if not group_ref:
            continue
        for child in group.get("children") or []:
            child_ref = (child or {}).get("$ref", "")
            if child_ref:
                out[child_ref] = group_ref
    return out


def _compute_llm_auto_applied(llm_verdict: dict | None) -> bool:
    """Phase 5 Sprint 4.5 — derive whether the LLM verdict will be
    auto-applied by the chunker overlay (FR-1/FR-5).

    Returns True iff:
      * verdict exists,
      * confidence ≥ LLM_AUTO_APPLY_THRESHOLD,
      * AND verdict is not curator-overridden (caller propagates flag).

    The chunker overlay also checks ``reviewer_override`` on the
    item itself, but this helper sees only the verdict dict; the
    full check happens in ``apply_llm_overlays_inplace`` (caller
    derives the final inclusion at chunking time).
    """
    if not llm_verdict:
        return False
    from vetdoc.application.llm_curator_overlay import LLM_AUTO_APPLY_THRESHOLD
    conf = llm_verdict.get("llm_confidence")
    if not isinstance(conf, (int, float)):
        return False
    return conf >= LLM_AUTO_APPLY_THRESHOLD


def build_page_view(
    page_seq: list[tuple[dict, str]],
    *,
    footnotes: list[tuple[str, str]] | None = None,
    footnotes_by_table_ref: dict[str, list[tuple[str, str]]] | None = None,
    text_to_list_group: dict[str, str] | None = None,
    llm_verdicts_by_self_ref: dict[str, dict] | None = None,
) -> tuple[list[dict], str]:
    """Convert a walker-produced sequence of (item, kind) into the API
    response shape: a list of element records + a stitched Markdown string.

    Pure function — no I/O, no DB, no FastAPI. Unit-testable in isolation.
    Extracted to lock down regressions like the page-9 picture-text bug
    where VLM-described pictures rendered as empty cells because the
    handler only read `item.get("text")` (always empty for Docling pictures).

    Output contract:
      - Each element dict has the same shape returned by
        `GET /pages/{n}/parsed`:
        element_index, self_ref, label, content_role, content_role_confidence,
        content_role_reason, bbox, reviewer_override,
        reviewer_include_in_chunks, text.
      - Per-kind text rules:
        * tables  → `render_table_to_markdown(item["data"], footnotes=...)`.
          When ``footnotes`` is non-empty, markers like ``*`` / ``p.i.`` are
          unfolded inline in each cell so the reviewer sees the same text
          the chunker will embed.
        * pictures → bold caption + vlm_description.text + structured-content
          hint, joined by blank lines. Empty text when nothing is available.
        * headings (label contains "header") → Markdown heading promotion
          based on `item.level` (clamped to 1..6).
        * default → `item.get("text", "")`.
      - Markdown string is the join of element texts that are non-empty,
        with headings rendered as `# ... ######` lines.
    """
    elements: list[dict] = []
    md_lines: list[str] = []
    for element_index, (item, kind) in enumerate(page_seq):
        label = item.get("label", "") or kind

        self_ref_value = item.get("self_ref")
        group_ref_value: str | None = None
        if text_to_list_group and self_ref_value:
            group_ref_value = text_to_list_group.get(self_ref_value)

        # Phase 5 FR-5: surface LLM verdict alongside heuristic role
        # so the frontend can render the 3-state badge
        # (agreement / disagreement / low confidence). The verdict lives
        # in `parse_pages.element_overrides[]` with
        # `override_type="llm_verdict"`; the caller passes the latest
        # entry per self_ref via `llm_verdicts_by_self_ref`.
        llm_verdict: dict | None = None
        if llm_verdicts_by_self_ref and self_ref_value:
            llm_verdict = llm_verdicts_by_self_ref.get(self_ref_value)

        base_record = {
            "element_index": element_index,
            "self_ref": self_ref_value,
            "label": label,
            "content_role": item.get("content_role"),
            "content_role_confidence": item.get("content_role_confidence"),
            "content_role_reason": item.get("content_role_reason"),
            "bbox": (item.get("prov") or [{}])[0].get("bbox"),
            "reviewer_override": item.get("reviewer_override", False),
            "reviewer_include_in_chunks":
                item.get("reviewer_include_in_chunks"),
            # FR (2026-05-24): when this item is a child of a Docling
            # ``label="list"`` group, expose the group's self_ref so the
            # frontend can collapse consecutive members into one GroupCard
            # and apply batch Include/Exclude or type override.
            "group_ref": group_ref_value,
            # Phase 5 FR-5: LLM curator verdict (null when no LLM pass
            # has run for this element yet).
            "llm_role": (llm_verdict or {}).get("llm_role"),
            "llm_confidence": (llm_verdict or {}).get("llm_confidence"),
            "llm_reason": (llm_verdict or {}).get("llm_reason"),
            "llm_disagrees_with_heuristic":
                bool((llm_verdict or {}).get("disagrees_with_heuristic", False)),
            "llm_needs_review":
                bool((llm_verdict or {}).get("needs_review", False)),
            "llm_prompt_version": (llm_verdict or {}).get("prompt_version"),
            # Phase 5 Sprint 4.5 pivot: LLM-authoritative. ``llm_auto_applied``
            # tells the UI that the chunker WILL respect the LLM verdict
            # (confidence ≥ LLM_AUTO_APPLY_THRESHOLD AND no curator override).
            # Computed once here so frontend doesn't have to mirror the
            # threshold constant.
            "llm_auto_applied": _compute_llm_auto_applied(llm_verdict),
        }

        if kind == "tables":
            # Per-table footnote scope takes priority — a page can carry
            # multiple tables with conflicting `1`/`2` anchors pointing to
            # different definitions (FR-QA8 per-table scoping, 2026-05-24).
            table_ref = item.get("self_ref") or ""
            scoped_fns: list[tuple[str, str]] | None = None
            if footnotes_by_table_ref is not None:
                scoped_fns = footnotes_by_table_ref.get(table_ref)
            fns = scoped_fns if scoped_fns is not None else footnotes
            rendered = render_table_to_markdown(
                item.get("data") or {}, footnotes=fns,
            )
            if rendered:
                elements.append({**base_record, "text": rendered})
                md_lines.append(rendered)
            continue

        if kind == "pictures":
            # `item["text"]` is empty for Docling pictures. The narrative
            # lives under vlm_description.text, the caption under
            # caption_text. Without this branch a VLM-described picture
            # (incl. structured-content masters) renders as an empty cell.
            vlm = item.get("vlm_description") or {}
            vlm_text = (
                (vlm.get("text") or "").strip() if isinstance(vlm, dict) else ""
            )
            caption = (item.get("caption_text") or "").strip()
            structure = (
                vlm.get("structure") if isinstance(vlm, dict) else None
            )
            parts: list[str] = []
            if caption:
                parts.append(f"**{caption}**")
            if vlm_text:
                parts.append(vlm_text)
            if structure and isinstance(structure, dict):
                kind_name = structure.get("kind", "structured")
                parts.append(f"_(structured content: {kind_name})_")
            text = "\n\n".join(parts)
            elements.append({**base_record, "text": text})
            if text.strip():
                md_lines.append(text)
            continue

        text = item.get("text", "") or ""
        if "header" in str(label).lower() and text:
            level = max(1, min(int(item.get("level") or 2), 6))
            elements.append({**base_record, "text": text})
            md_lines.append(f"{'#' * level} {text}")
            continue

        elements.append({**base_record, "text": text})
        if text.strip():
            md_lines.append(text)

    return elements, "\n\n".join(md_lines)


def _iter_body_in_order(data: dict):
    """Yield (item_dict, kind) tuples in document reading order.

    Docling stores items in flat arrays (texts/tables/pictures/groups) and
    records the canonical reading order via JSON Pointers in body.children.

    Group recursion: body.children may reference `#/groups/N` — a Docling
    group such as a bullet list whose actual content lives in
    `groups[N].children` as further refs. We recurse so list_items don't
    become orphans hidden from the UI / chunker.

    Caption injection: a table's `captions[]` field holds refs to text items
    that Docling does NOT include in body.children — it considers them
    "owned" by the table. We yield those captions right BEFORE the parent.
    """
    pools = {
        "texts": data.get("texts") or [],
        "tables": data.get("tables") or [],
        "pictures": data.get("pictures") or [],
        "groups": data.get("groups") or [],
    }
    body = data.get("body") or {}
    children = body.get("children") if isinstance(body, dict) else None

    if not children:
        # Fallback: flat order — texts, then tables, then pictures.
        for kind in ("texts", "tables", "pictures"):
            for item in pools[kind]:
                yield item, kind
        return

    seen_groups: set[int] = set()
    yield from _walk_children(children, pools, seen_groups)


def _walk_children(children: list, pools: dict, seen_groups: set[int]):
    """Recurse children refs; expand groups, inject table/picture captions."""
    for child in children:
        ref = (child or {}).get("$ref", "")
        parts = ref.lstrip("#/").split("/")
        if len(parts) != 2:
            continue
        kind, idx_str = parts
        if kind not in pools:
            continue
        try:
            idx = int(idx_str)
        except ValueError:
            continue
        pool = pools[kind]
        if not (0 <= idx < len(pool)):
            continue
        item = pool[idx]

        if kind == "groups":
            group_id = id(item)
            if group_id in seen_groups:
                continue
            seen_groups.add(group_id)
            yield from _walk_children(
                item.get("children") or [], pools, seen_groups,
            )
            continue

        if kind in ("tables", "pictures"):
            for cap_item in _resolve_refs(item.get("captions") or [], pools):
                yield cap_item, "texts"

        yield item, kind


def _resolve_refs(refs: list, pools: dict) -> list:
    """Turn a list of {'$ref': '#/texts/6'} into the actual item dicts."""
    out = []
    for r in refs:
        ref = (r or {}).get("$ref", "")
        parts = ref.lstrip("#/").split("/")
        if len(parts) != 2:
            continue
        kind, idx_str = parts
        try:
            idx = int(idx_str)
        except ValueError:
            continue
        pool = pools.get(kind, [])
        if 0 <= idx < len(pool):
            out.append(pool[idx])
    return out


async def _ensure_document(session, document_id: UUID) -> DocumentORM:
    doc = await session.get(DocumentORM, document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")
    return doc


# ── GET /pages ────────────────────────────────────────────────────────────

@router.get("/pages", response_model=ParsePagesList)
async def list_pages(
    document_id: UUID,
    session: SessionDep,
    status_filter: str | None = Query(default=None, alias="status",
                                       description="comma-separated: ok,warning,error,approved,rejected"),
    page: int = Query(default=1, ge=1),
    # 2026-05-25: bumped le=500 → le=2000 after Small Animal IM (1608 pages)
    # showed only 50 pages in PageNavigator. Default 50 kept (UI overrides
    # via per_page=2000 to fetch all pages of large books). 2000 covers any
    # realistic veterinary textbook; beyond that the navigator UX itself
    # would need redesign (scrollable list / virtual scrolling).
    per_page: int = Query(default=50, ge=1, le=2000),
) -> ParsePagesList:
    await _ensure_document(session, document_id)

    base_query = select(ParsePageORM).where(ParsePageORM.document_id == document_id)

    if status_filter:
        wanted = {s.strip() for s in status_filter.split(",") if s.strip()}
        if wanted:
            base_query = base_query.where(ParsePageORM.status.in_(wanted))

    base_query = base_query.order_by(ParsePageORM.page_number)
    offset = (page - 1) * per_page
    rows = (await session.scalars(base_query.offset(offset).limit(per_page))).all()

    # Lightweight counts for the badges in the navigator (over all pages, not page-windowed).
    all_rows = (await session.scalars(
        select(ParsePageORM).where(ParsePageORM.document_id == document_id)
    )).all()
    counts: dict[str, int] = {}
    for r in all_rows:
        counts[r.status] = counts.get(r.status, 0) + 1

    return ParsePagesList(
        pages=[_to_page_read(r) for r in rows],
        total=len(all_rows),
        pages_by_status=counts,
    )


def _latest_override_at(overrides: list[dict] | None) -> datetime | None:
    """Pick the most recent created_at across the override list, parsing the
    ISO strings on read. JSONB values aren't auto-typed so we parse defensively.
    """
    if not overrides:
        return None
    latest: datetime | None = None
    for o in overrides:
        raw = o.get("created_at")
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            continue
        if latest is None or dt > latest:
            latest = dt
    return latest


def _to_page_read(row: ParsePageORM) -> ParsePageRead:
    base = ParsePageRead.model_validate(row)
    base.last_override_at = _latest_override_at(row.element_overrides)
    return base


# ── GET /pages/{n}/image ──────────────────────────────────────────────────

@router.get("/pages/{page_number}/image")
async def get_page_image(
    document_id: UUID,
    page_number: int,
    session: SessionDep,
):
    await _ensure_document(session, document_id)

    settings = get_settings()
    try:
        # OWASP A01/A03 — page_image_path resolves to absolute path and
        # asserts containment under processed_dir/{doc_id}/pages.
        target = page_image_path(settings.processed_dir, str(document_id), page_number)
    except ValueError as exc:
        logger.warning("path traversal attempt: doc=%s page=%s: %s",
                       document_id, page_number, exc)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not target.exists():
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"PNG for page {page_number} not found (parsing may not be complete)",
        )

    return FileResponse(
        target,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


# ── GET /pages/{n}/crop ───────────────────────────────────────────────────

@router.get("/pages/{page_number}/crop")
async def get_page_crop(
    document_id: UUID,
    page_number: int,
    session: SessionDep,
    l: float = Query(..., description="bbox left (PDF pt, BOTTOMLEFT origin)"),
    t: float = Query(..., description="bbox top"),
    r: float = Query(..., description="bbox right"),
    b: float = Query(..., description="bbox bottom"),
):
    """Return a PNG of the bbox region on the page.

    Used by RegionSelector (region re-parse feature) to show a preview of
    what the reviewer selected before submitting it for re-processing.
    bbox is in PDF points, BOTTOMLEFT origin — same as Docling provenance.
    """
    await _ensure_document(session, document_id)
    settings = get_settings()

    if r <= l or t <= b:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"invalid bbox: l={l} t={t} r={r} b={b} "
                   "(expect r>l and t>b for BOTTOMLEFT origin)",
        )

    try:
        crop = crop_bbox(
            settings.processed_dir, str(document_id), page_number,
            {"l": l, "t": t, "r": r, "b": b},
        )
    except CropError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    buf = _io.BytesIO()
    crop.save(buf, format="PNG")
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="image/png",
        # Crops are deterministic for a given (doc,page,bbox); cache briefly.
        headers={"Cache-Control": "public, max-age=300"},
    )


# ── GET /pages/{n}/parsed ─────────────────────────────────────────────────

@router.get("/pages/{page_number}/parsed", response_model=ParsedPageContent)
async def get_page_parsed(
    document_id: UUID,
    page_number: int,
    session: SessionDep,
) -> ParsedPageContent:
    page = await session.scalar(
        select(ParsePageORM).where(
            ParsePageORM.document_id == document_id,
            ParsePageORM.page_number == page_number,
        )
    )
    if page is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"parse_pages row not found for page {page_number}",
        )

    # Read parsed.json artifact for markdown + element details. Containment
    # check defends against accidentally serving files outside processed_dir.
    settings = get_settings()
    processed_root = (Path(settings.processed_dir) / str(document_id)).resolve()
    parsed_root = Path(settings.processed_dir).resolve()
    try:
        processed_root.relative_to(parsed_root)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="invalid path")

    parsed_json_path = processed_root / "parsed.json"
    markdown = ""
    elements: list[dict] = []
    if parsed_json_path.exists():
        try:
            data = json.loads(parsed_json_path.read_text(encoding="utf-8"))
            # Use the shared walker — handles body.children reading order,
            # group expansion, caption injection, AND orphan recovery (e.g.
            # stylized headings that Docling left out of body.children).
            pages_seq = walk_pages(data)

            # Footnotes (e.g. "* In specialised laboratories only", "p.i.
            # post infection") sit as separate text items on the page; they
            # get unfolded into table cells so the reviewer sees the same
            # cell text the chunker will embed.
            #
            # FR-QA8 per-table scoping (2026-05-24): when a page has 2+
            # tables, each owns its own footnote definitions (1, 2, …
            # point to DIFFERENT text per table). Resolve each table's
            # scope independently via collect_footnotes_for_table so the
            # renderer doesn't cross-pollinate definitions.
            footnotes_by_table_ref: dict[str, list[tuple[str, str]]] = {}
            for item, kind in pages_seq.get(page_number, []):
                if kind == "tables":
                    table_ref = item.get("self_ref") or ""
                    if table_ref:
                        footnotes_by_table_ref[table_ref] = (
                            collect_footnotes_for_table(
                                data, table_ref, pages_seq=pages_seq,
                            )
                        )
            text_to_list_group = _build_text_to_list_group_map(data)

            # Phase 5 FR-5: latest LLM verdict per self_ref. Walks page
            # overrides once and keeps the most recent llm_verdict entry
            # per element (curator could re-run LLM, in which case the
            # newer verdict wins).
            llm_verdicts_by_self_ref: dict[str, dict] = {}
            for ov in (page.element_overrides or []):
                if not isinstance(ov, dict):
                    continue
                if ov.get("override_type") != "llm_verdict":
                    continue
                if ov.get("verdict_kind") and ov["verdict_kind"] != "role":
                    # Sprint 1 only handles role-pass verdicts; later
                    # sprints add group/merge/metadata kinds.
                    continue
                ref = ov.get("element_self_ref") or ""
                if not ref:
                    continue
                existing = llm_verdicts_by_self_ref.get(ref)
                if existing is None or (
                    ov.get("created_at", "") > existing.get("created_at", "")
                ):
                    llm_verdicts_by_self_ref[ref] = ov

            elements, markdown = build_page_view(
                pages_seq.get(page_number, []),
                footnotes_by_table_ref=footnotes_by_table_ref,
                text_to_list_group=text_to_list_group,
                llm_verdicts_by_self_ref=llm_verdicts_by_self_ref,
            )
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("failed reading parsed.json for %s: %s", document_id, exc)

    # Page dimensions in pt from parsed.json — let the front convert canvas
    # pixels to bbox coordinates without hardcoding the DPI constant.
    page_width_pt: float | None = None
    page_height_pt: float | None = None
    if parsed_json_path.exists():
        try:
            pages_meta = (json.loads(parsed_json_path.read_text(encoding="utf-8"))
                          .get("pages") or {})
            meta = pages_meta.get(str(page_number)) or pages_meta.get(page_number)
            if meta:
                size = meta.get("size", {}) or {}
                page_width_pt = size.get("width")
                page_height_pt = size.get("height")
        except (OSError, json.JSONDecodeError):
            pass

    return ParsedPageContent(
        page_number=page.page_number,
        markdown=markdown,
        elements=elements,
        ocr_used=page.ocr_used,
        ocr_confidence=page.ocr_confidence,
        text_length=page.text_length,
        page_width_pt=page_width_pt,
        page_height_pt=page_height_pt,
    )


# ── POST /pages/{n}/review ────────────────────────────────────────────────

@router.post("/pages/{page_number}/review", response_model=PageReviewResponse)
async def review_page(
    document_id: UUID,
    page_number: int,
    payload: PageReviewRequest,
    session: SessionDep,
) -> PageReviewResponse:
    try:
        page = await submit_page_review(
            session,
            PageReviewInput(
                document_id=document_id,
                page_number=page_number,
                status=payload.status,
                reviewer_note=payload.reviewer_note,
            ),
        )
    except GateError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=exc.detail) from exc

    return PageReviewResponse(
        page_number=page.page_number,
        status=page.status,
        reviewed_at=page.reviewed_at or datetime.now(timezone.utc),
    )


# ── GET /parse-report ─────────────────────────────────────────────────────

@router.get("/parse-report", response_model=ParseReportRead)
async def get_parse_report(document_id: UUID, session: SessionDep) -> ParseReportRead:
    await _ensure_document(session, document_id)

    report = await session.scalar(
        select(ParseReportORM).where(ParseReportORM.document_id == document_id)
    )
    if report is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail="Parse report not found (document not parsed yet)",
        )

    pages = (await session.scalars(
        select(ParsePageORM).where(ParsePageORM.document_id == document_id)
    )).all()

    pages_reviewed = sum(1 for p in pages if p.reviewed_at is not None)
    pages_approved = sum(1 for p in pages if p.status == "approved")
    pages_rejected = sum(1 for p in pages if p.status == "rejected")

    gate_data = gate_summary(list(pages))

    return ParseReportRead(
        document_id=report.document_id,
        total_pages=report.total_pages,
        pages_ok=report.pages_ok,
        pages_warning=report.pages_warning,
        pages_error=report.pages_error,
        pages_reviewed=pages_reviewed,
        pages_approved=pages_approved,
        pages_rejected=pages_rejected,
        checks=report.checks,
        elements_summary=report.elements_summary,
        gate=ParseReportGate(**gate_data),
    )


# ── POST /approve-parsing ─────────────────────────────────────────────────

@router.post("/approve-parsing", response_model=ApproveParsingResponse)
async def approve(document_id: UUID, session: SessionDep):
    try:
        doc = await approve_parsing(session, document_id)
    except GateError as exc:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": exc.detail,
                "blocking_pages": exc.blocking_pages,
                "rejected_pages": exc.rejected_pages,
            },
        )
    return ApproveParsingResponse(
        document_id=doc.id,
        status=doc.status,
        approved_at=datetime.now(timezone.utc),
    )
