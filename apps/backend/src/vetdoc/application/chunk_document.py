"""Use case: chunk_document.

Sync mode: when document has ≤ CHUNKING_SYNC_PAGE_THRESHOLD pages — runs in
the request-response cycle, returns the full chunks list immediately.

Async mode: above the threshold — enqueue Celery task, return 202 + task_id.

Both paths share the same chunker output and the same DB write logic — only
the orchestration differs. Gate-check (status == PARSE_APPROVED) lives at
the API layer, not here.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc.config import get_settings
from vetdoc.domain.content_role import is_informational
from vetdoc.infrastructure.chunking.langchain_chunker import (
    ChunkOut,
    LangChainChunker,
)
from vetdoc.infrastructure.db.models import (
    ChunkMetadataORM,
    ChunkORM,
    DocumentORM,
)
from vetdoc.infrastructure.parsers.docling_parser import (
    DoclingParser,
    ParsedDocument,
    ParsedElement,
    ParsedPage,
)
from vetdoc.infrastructure.parsers.document_walker import walk_pages
from vetdoc.infrastructure.parsers.table_render import (
    collect_footnotes_for_table,
    collect_page_footnote_refs,
    render_table_to_markdown,
)

logger = logging.getLogger(__name__)


def _resolve_refs(refs: list, pools: dict) -> list:
    """Turn `[{'$ref': '#/texts/6'}]` into the actual item dicts."""
    out: list[dict] = []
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


def _table_caption_text(item: dict, pools: dict) -> str:
    """Resolve a table's caption refs and join their text. Empty if none."""
    cap_items = _resolve_refs(item.get("captions") or [], pools)
    parts = [(c.get("text") or "").strip() for c in cap_items]
    return " ".join(p for p in parts if p)


def _load_raw_parsed(document_id: UUID) -> dict:
    """Read processed/{doc_id}/parsed.json into a dict. Pure file IO."""
    settings = get_settings()
    parsed_path = Path(settings.processed_dir) / str(document_id) / "parsed.json"
    if not parsed_path.exists():
        raise FileNotFoundError(
            f"parsed.json not found for {document_id} at {parsed_path}"
        )
    return json.loads(parsed_path.read_text(encoding="utf-8"))


def _load_parsed_document(document_id: UUID) -> ParsedDocument:
    """Read processed/{doc_id}/parsed.json and delegate to the pure parser.

    Note: this NO-LLM-overlay path is kept for callers that don't have an
    AsyncSession (one-shot scripts, tests). ``perform_chunking`` uses a
    different path that applies LLM overlays before parsing (Sprint 4.5).
    """
    return _parsed_document_from_raw(_load_raw_parsed(document_id))


def _parsed_document_from_raw(raw: dict) -> ParsedDocument:
    """Convert a raw parsed.json dict into a ParsedDocument — pure function,
    no I/O, unit-testable.

    Walks `body.children` for canonical reading order. Captions referenced
    by tables/pictures are NOT emitted as standalone paragraph elements —
    they are inlined into the table chunk so RAG retrieval keeps "Table 5.3.1
    — Amoxicillin Dosage Guidelines" attached to the dosage grid. Without
    that, a chunk of pure `| Species | Dose | ... |` looks anonymous to the
    Phase 2 agent and breaks Refusal Mechanism reasoning.
    """
    pools = {
        "texts": raw.get("texts") or [],
        "tables": raw.get("tables") or [],
        "pictures": raw.get("pictures") or [],
    }

    # Collect text indices that are "owned" by a table/picture caption — they
    # must NOT be emitted as standalone paragraph elements (they get inlined
    # into the table chunk via render_table_to_markdown + caption prefix).
    consumed_text_refs: set[str] = set()
    for collection in ("tables", "pictures"):
        for item in pools[collection]:
            for ref in item.get("captions") or []:
                consumed_text_refs.add((ref or {}).get("$ref", ""))

    # FR-QA8 (2026-05-24): also consume text items that qualify as footnotes —
    # their definition is already folded inline into the relevant table cell
    # via render_table_to_markdown(footnotes=…). Emitting them as standalone
    # body chunks would duplicate the same definition in Chroma (once inside
    # the table chunk, once as a sibling 5-word fragment). This skip is
    # INDEPENDENT of content_role: if the structural signal in
    # collect_page_footnote_refs fires, the chunker skips the source ref
    # even when the on-disk parsed.json still says role=body_text (e.g. it
    # was produced before the 2026-05-24 classifier extension landed).
    pages_meta = raw.get("pages") or {}
    page_nos: set[int] = set()
    if isinstance(pages_meta, dict):
        for k in pages_meta.keys():
            try:
                page_nos.add(int(k))
            except (TypeError, ValueError):
                continue
    for txt in pools["texts"]:
        for prov in txt.get("prov") or []:
            pn = (prov or {}).get("page_no")
            if isinstance(pn, int):
                page_nos.add(pn)
    for pn in page_nos:
        consumed_text_refs.update(
            collect_page_footnote_refs(
                pools["texts"], pn, tables=pools["tables"],
            ),
        )

    # Walk via the shared helper — single source of truth for body order,
    # group expansion, and orphan recovery.
    pages_seq = walk_pages(raw)

    page_count = len(raw.get("pages") or {})
    per_page_elements: dict[int, list[ParsedElement]] = {}
    per_page_text: dict[int, list[str]] = {}
    skipped_meta = 0

    # FR-QA12 (2026-05-24): aggregate consecutive list_items on a page into
    # one markdown-list chunk. Docling emits each bullet point as a separate
    # `list_item` text, prefixed with a raw font glyph (\x84, •, ▪) extracted
    # from the PDF's bullet character. As-is, each bullet became its own
    # chunk in Chroma, losing the logical grouping (e.g. ESCCAP page 38
    # "Diagnosis" section: 4 diagnostic methods became 4 disconnected
    # entries). Buffering consecutive list_items + emitting them as a
    # single `- ...` markdown list keeps semantic atomic unity while
    # individual bullets stay distinguishable (- prefix preserved).
    def _strip_bullet_glyph(text: str) -> str:
        """Strip leading bullet glyph chars that Docling extracted from the
        PDF's bullet font (\\x84, •, ▪, ■, ‣, etc.). Drop them so we can
        prepend a canonical `- ` markdown marker."""
        stripped = text.lstrip()
        while stripped and not stripped[0].isalnum() and stripped[0] not in '"\'(„«':
            stripped = stripped[1:].lstrip()
        return stripped

    # Iterate pages in order; within each page the helper already merged
    # body items with bbox-positioned orphans.
    for page_no in sorted(pages_seq.keys()):
        page_count = max(page_count, page_no)
        list_buffer: list[str] = []

        def _flush_list_buffer() -> None:
            if not list_buffer:
                return
            merged = "\n".join(f"- {entry}" for entry in list_buffer)
            elem = ParsedElement(type="list", text=merged)
            per_page_elements.setdefault(page_no, []).append(elem)
            per_page_text.setdefault(page_no, []).append(merged)
            list_buffer.clear()

        for item, kind in pages_seq[page_no]:
            text = (item.get("text") or "").strip()
            label = (item.get("label") or kind).lower()
            self_ref = item.get("self_ref", "")

            # Skip texts that are caption-of-some-table/picture; they get inlined
            # into the table element below.
            # Sprint 4.6 D-13/D-14 follow-up: when LLM curator applied a
            # merge/group hint that designates this text as the HOST of a
            # combined chunk (containing the rendered table body), do NOT
            # skip. The structural caption-ownership filter exists to
            # avoid double-emission when the chunker's own table branch
            # absorbs the caption — but here the table itself is marked
            # ``reviewer_replaced_by`` and won't be yielded, so the
            # caption-text IS the canonical chunk. Without this carve-
            # out, ESCCAP GL3 page 11 Table 5 was lost entirely (caption
            # filtered + table replaced → zero chunks).
            if (
                kind == "texts"
                and self_ref in consumed_text_refs
                and not item.get("applied_llm_hints")
            ):
                continue

            # Content classifier filter (plan §0.4 + Content Filtering patch):
            # elements tagged with a META role (References, Acknowledgements,
            # headers/footers, watermarks, ...) are dropped from the chunk stream.
            # is_informational() defaults to True for un-tagged elements so an
            # un-classified document never silently loses content.
            #
            # Reviewer override (`reviewer_include_in_chunks`) — set by
            # PATCH /elements/{i}/inclusion — wins over the classifier:
            #   - True  → force-include even if role is META
            #   - False → force-exclude even if role is INFORMATIONAL
            # Absent → fall back to is_informational(role).
            override_include = item.get("reviewer_include_in_chunks")
            role = item.get("content_role")
            if override_include is False:
                skipped_meta += 1
                continue
            if override_include is None and not is_informational(role):
                skipped_meta += 1
                continue

            # FR-QA12: consecutive list_items aggregate into one markdown-list
            # chunk. Buffer the bullet text (with the font-glyph prefix
            # stripped); flush downstream when a non-list element is seen.
            if label == "list_item":
                cleaned = _strip_bullet_glyph(text)
                if cleaned:
                    list_buffer.append(cleaned)
                continue

            # Any non-list element terminates the current bullet group.
            _flush_list_buffer()

            if kind == "tables":
                data = item.get("data", {}) or {}
                rows = data.get("num_rows")
                cols = data.get("num_cols")
                # Unfold footnotes that live on the same page as the table.
                # The standalone footnote text items are filtered upstream by
                # the META content_role / consumed-ref set; here we inline
                # their definitions into the cell text so the chunk is
                # self-contained.
                #
                # FR-QA8 per-table scoping (2026-05-24): pages with multiple
                # tables (e.g. dermato-fixture page 38 — Table 16 + Table 17)
                # have separate `1`/`2` definitions per table. Use the
                # reading-order-scoped collector so each table gets ITS OWN
                # footnotes; the page-wide collector cross-pollinated them.
                footnotes = collect_footnotes_for_table(
                    raw, self_ref, pages_seq=pages_seq,
                )
                grid_md = render_table_to_markdown(data, footnotes=footnotes) or text
                caption = _table_caption_text(item, pools)
                # Caption inline as bold first line — keeps the chunk self-describing
                # for Phase 2 RAG without polluting the grid structure.
                full_text = f"**{caption}**\n\n{grid_md}" if caption else grid_md
                element = ParsedElement(
                    type="table", text=full_text, rows=rows, cols=cols
                )
            elif kind == "pictures":
                cap = item.get("caption_text") or _table_caption_text(item, pools) or text
                # VLM description (if previously generated via Bedrock) joins
                # the caption to form a searchable chunk. Strategy from VLM
                # benchmark §7.2: caption from textbook is ground truth (the
                # author named the organism); VLM adds visual context but
                # NEVER replaces expert attribution. If caption is missing we
                # still emit the chunk so the VLM description doesn't get lost.
                vlm = item.get("vlm_description") or {}
                vlm_text = (vlm.get("text") or "").strip() if isinstance(vlm, dict) else ""
                vlm_structure = vlm.get("structure") if isinstance(vlm, dict) else None
                # Structured-content path (specs/phase-1-structured-content):
                # if VLM extracted a typed structure, hand it to the
                # structured chunker instead of producing a single image
                # chunk. The caption (when present) is prepended to the
                # narrative so it stays attached for citation.
                if isinstance(vlm_structure, dict) and vlm_structure.get("kind"):
                    narrative = vlm_text or cap or text
                    if cap and cap not in narrative:
                        narrative = f"**{cap}**\n\n{narrative}"
                    element = ParsedElement(
                        type="structured",
                        text=narrative,
                        structure=vlm_structure,
                    )
                    per_page_elements.setdefault(page_no, []).append(element)
                    if element.text:
                        per_page_text.setdefault(page_no, []).append(element.text)
                    continue
                if not cap and not vlm_text:
                    continue
                if cap and vlm_text:
                    body = f"**{cap}**\n\nVisual description: {vlm_text}"
                elif vlm_text:
                    body = f"Visual description: {vlm_text}"
                else:
                    body = cap
                element = ParsedElement(type="image_caption", text=body)
            elif "header" in label:
                level = item.get("level") or 1
                element = ParsedElement(type="heading", text=text, level=int(level))
            elif text:
                # NOTE: a previous `elif "list" in label:` branch lived here.
                # It's now unreachable: the `if label == "list_item":` handler
                # above buffers and continues, and Docling group-level "list"
                # items (without "_item") are never yielded by the walker —
                # walker recurses into group children. Removed 2026-05-24.
                element = ParsedElement(type="paragraph", text=text)
            else:
                continue

            per_page_elements.setdefault(page_no, []).append(element)
            if element.text:
                per_page_text.setdefault(page_no, []).append(element.text)

        # End of page — flush any remaining bullet group (page ends with a
        # list). Don't carry the buffer across pages — a list that visually
        # continues on the next page is still emitted as two separate
        # chunks to keep page citations clean.
        _flush_list_buffer()

    if skipped_meta:
        logger.info(
            "chunker: skipped %d META elements (content_role filter)", skipped_meta,
        )

    pages = [
        ParsedPage(
            page_number=pn,
            text="\n\n".join(per_page_text.get(pn, [])),
            markdown="",
            elements=per_page_elements.get(pn, []),
        )
        for pn in range(1, max(page_count, 0) + 1)
    ]

    return ParsedDocument(
        page_count=page_count, pages=pages, full_markdown="", raw_json=raw
    )


async def perform_chunking(
    session: AsyncSession, document_id: UUID
) -> list[ChunkOut]:
    """Read parsed.json, apply LLM curator overlays (Sprint 4.5), run
    chunker, persist rows. Returns the chunks for immediate response in
    sync mode. Idempotent — wipes existing rows first.

    LLM overlay flow:
      1. Load raw parsed.json from disk.
      2. Load LLM overlays from DB (role verdicts + merge/group hints).
      3. Apply overlays in-place to raw (auto-flip roles, combine
         merge/group members). Curator overrides skipped.
      4. Pass mutated raw to chunker.
    """
    from vetdoc.application.llm_curator_overlay import (
        apply_llm_overlays_inplace,
        load_llm_overlay,
    )

    raw = _load_raw_parsed(document_id)
    overlay = await load_llm_overlay(session, document_id)
    if overlay.has_any:
        counts = apply_llm_overlays_inplace(raw, overlay)
        logger.info(
            "chunk_document: LLM overlay applied (doc=%s) — %s",
            document_id, counts,
        )
    parsed = _parsed_document_from_raw(raw)
    chunker = LangChainChunker()
    chunks = chunker.chunk_document(parsed)

    await session.execute(delete(ChunkORM).where(ChunkORM.document_id == document_id))
    await session.flush()

    for c in chunks:
        # Pre-assigned id (used by structured-content masters so children can
        # set parent_chunk_id before flush) — otherwise let the ORM generate.
        orm_kwargs: dict = dict(
            document_id=document_id,
            index=c.index,
            text=c.text,
            content_type=c.content_type,
            page_start=c.page_start,
            page_end=c.page_end,
            bbox=c.bbox,
            heading_path=c.heading_path,
            source_hash=c.source_hash,
            validation_status="pending",
        )
        if c.id is not None:
            orm_kwargs["id"] = c.id
        chunk_row = ChunkORM(**orm_kwargs)
        chunk_row.chunk_metadata = ChunkMetadataORM(
            structured_content_id=c.structured_content_id,
            structured_content_kind=c.structured_content_kind,
            structured_content_role=c.structured_content_role,
            structured_content_index=c.structured_content_index,
            parent_chunk_id=c.parent_chunk_id,
            structure=c.structure,
        )
        session.add(chunk_row)

    doc = await session.get(DocumentORM, document_id)
    if doc is not None:
        doc.status = "chunked"
        # Clear stale error from a prior failed run so the UI doesn't
        # keep showing an old traceback after status flips back to success.
        doc.error = None

    await session.flush()
    logger.info("chunk_document: persisted %d chunks for %s", len(chunks), document_id)

    # Sprint 4.5 — auto re-enqueue LLM curator metadata pass.
    # Role/group/merge passes ran after parse_pdf finalize (see
    # parsing_tasks._enqueue_llm_curator_if_allowed). Metadata pass was
    # skipped at that time because chunks didn't exist yet. Now they do.
    # ``llm_curator_full_pass`` checks ``documents.llm_passes_completed``
    # and only runs the metadata sub-pass when role/group/merge are
    # already done. If LLM curator wasn't run at all (env disabled or
    # red tier without force-run), this enqueue is a no-op because the
    # task's cost-gate (INV-9) blocks before any Bedrock call.
    if doc is not None:
        _enqueue_metadata_pass_if_allowed(doc)

    return chunks


def _enqueue_metadata_pass_if_allowed(doc: DocumentORM) -> None:
    """Trigger ``llm_curator_full_pass`` after chunking finishes.

    Multiple short-circuits skip the enqueue cleanly:
      * ``settings.llm_curator_enabled=False`` — env kill switch.
      * ``llm_skipped_reason`` set without ``llm_forced_run_at`` — doc
        was explicitly dismissed or red-tier.
      * No ``llm_cost_estimate_usd`` — cost gate never ran.

    All three conditions are double-checked inside the orchestrator's
    ``_check_cost_gate`` (D-4 defence-in-depth from Sprint 4), so even
    if this hook fires by mistake, INV-9 holds.
    """
    settings = get_settings()
    if not settings.llm_curator_enabled:
        logger.info(
            "chunk_document: LLM curator disabled by settings — skip metadata enqueue (doc=%s)",
            doc.id,
        )
        return
    if doc.llm_skipped_reason and doc.llm_forced_run_at is None:
        logger.info(
            "chunk_document: LLM curator skipped (reason=%s) — no metadata enqueue (doc=%s)",
            doc.llm_skipped_reason, doc.id,
        )
        return
    try:
        from vetdoc.workers.llm_curator_tasks import llm_curator_full_pass
        llm_curator_full_pass.delay(str(doc.id))
        logger.info(
            "chunk_document: LLM curator metadata pass enqueued (doc=%s)",
            doc.id,
        )
    except Exception as exc:  # noqa: BLE001 — broker outage non-fatal
        logger.warning(
            "chunk_document: LLM curator enqueue failed (doc=%s): %s — skip",
            doc.id, exc,
        )


async def get_existing_chunks(
    session: AsyncSession, document_id: UUID
) -> list[ChunkORM]:
    rows = (
        await session.scalars(
            select(ChunkORM)
            .where(ChunkORM.document_id == document_id)
            .order_by(ChunkORM.index)
        )
    ).all()
    return list(rows)
