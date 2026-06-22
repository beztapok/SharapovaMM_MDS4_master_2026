"""Celery parsing tasks. Phase 1 plan §5.7.

parse_pdf is the heavy task:
  PARSING → Docling parse → pdftoppm → per-page QA → parse_pages → parse_report → PARSED

Errors are caught and persisted to Document.error / status=failed so the
worker process never dies on bad input (would block the queue otherwise).
"""

from __future__ import annotations

import json
import logging
import re
import traceback
from pathlib import Path

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from vetdoc.config import get_settings
from vetdoc.infrastructure.db.models import (
    DocumentORM,
    ParsePageORM,
    ParseReportORM,
)
from vetdoc.infrastructure.parsers.content_classifier import (
    ClassifiedElement,
    classify_page_elements,
    detect_repeated_headers,
    page_classification_summary,
    summarize_classification,
)
from vetdoc.infrastructure.parsers.correction_engine import apply_rules_to_document
from vetdoc.infrastructure.parsers.docling_parser import DoclingParser
from vetdoc.infrastructure.parsers.document_walker import walk_pages
from vetdoc.infrastructure.parsers.page_renderer import render_pages
from vetdoc.infrastructure.parsers.qa_checks import (
    count_elements,
    run_document_checks,
    run_page_checks,
    summarize_elements,
)
from vetdoc.workers.celery_app import app

logger = logging.getLogger(__name__)


# FR-UX12 heartbeat cadence — every N pages parse_pdf updates
# documents.parse_progress + documents.updated_at so the frontend sees
# live progress AND the reconcile watchdog can detect a stuck worker
# by checking ``updated_at < NOW() - INTERVAL '30 minutes'``. N=5 is a
# compromise: small enough that a 50-page book shows progress 10×,
# big enough that we don't UPDATE the row 1500× on a textbook.
HEARTBEAT_EVERY_PAGES: int = 5


def _sync_session() -> Session:
    """Workers run sync code (Celery), so use the sync URL + a sync engine.

    Plan §3.5 keeps two URLs in env precisely so Alembic and workers don't
    have to deal with asyncpg. Reusing DATABASE_URL_SYNC here.
    """
    settings = get_settings()
    engine = create_engine(settings.database_url_sync, pool_pre_ping=True)
    return Session(bind=engine, expire_on_commit=False)


def _enqueue_llm_curator_if_allowed(
    session: Session, doc: DocumentORM, total_pages: int,
) -> None:
    """Pre-flight cost gate for the Phase 5 LLM curator (INV-9).

    Computes the estimator's pure projection, writes it to
    ``documents.llm_cost_estimate_usd``, and either:

      * enqueues ``llm_curator_full_pass`` (green / amber tier), OR
      * sets ``llm_skipped_reason="cost_too_high"`` (red tier).

    **No Bedrock API call** can happen before this gate clears (AC-10).
    The settings kill-switch ``llm_curator_enabled=False`` short-circuits
    everything for budget-constrained environments.

    Failures here are non-fatal — LLM curator is advisory. If estimator
    or enqueue raises, log + clear estimate and continue with
    heuristic-only flow.
    """
    settings = get_settings()
    if not settings.llm_curator_enabled:
        logger.info(
            "parse_pdf: LLM curator disabled by settings — skip enqueue (doc=%s)",
            doc.id,
        )
        doc.llm_skipped_reason = "user_disabled"
        return

    try:
        from vetdoc.core.llm_pricing import estimate_curator_cost
        estimate = estimate_curator_cost(total_pages)
    except Exception as exc:  # noqa: BLE001 — defensive: estimator must never fail parse_pdf
        logger.warning(
            "parse_pdf: cost estimator failed (doc=%s): %s — skip LLM enqueue",
            doc.id, exc,
        )
        return

    doc.llm_cost_estimate_usd = estimate.estimate_usd

    if estimate.tier == "red":
        doc.llm_skipped_reason = "cost_too_high"
        logger.info(
            "parse_pdf: LLM curator skipped doc=%s — estimate=$%.4f exceeds amber cap",
            doc.id, estimate.estimate_usd,
        )
        return

    # green / amber → auto-enqueue. Clear any previous skip reason so a
    # re-parse of a previously-red document picks up cleanly.
    doc.llm_skipped_reason = None
    try:
        from vetdoc.workers.llm_curator_tasks import llm_curator_full_pass
        llm_curator_full_pass.delay(str(doc.id))
        logger.info(
            "parse_pdf: LLM curator enqueued doc=%s tier=%s estimate=$%.4f",
            doc.id, estimate.tier, estimate.estimate_usd,
        )
    except Exception as exc:  # noqa: BLE001 — broker outage should not fail parse
        logger.warning(
            "parse_pdf: LLM curator enqueue failed (doc=%s): %s — skip",
            doc.id, exc,
        )


def _classify_raw_json(
    raw_json: dict,
    document_language: str,
) -> dict[int, list[ClassifiedElement]]:
    """Run the content classifier over the parsed.json view.

    Walks body.children in document order, groups items per page (with table
    captions injected before tables — same rule as parse_review API), runs
    the classifier with sticky-section threading across pages, and MUTATES
    raw_json in place to add `content_role`/confidence/reason fields to each
    classified item. Returns the per-page classification for the caller to
    persist into parse_pages.

    Items are mutated by `self_ref` lookup so the per-element role lands on
    the actual JSON entry (not on a copy).
    """
    # Build classifier-input shape: list of dicts with {type, text, label,
    # _src} per page. _src is a back-pointer so we can mutate the original
    # JSON dict with the assigned content_role after classification.
    per_page_inputs: dict[int, list[dict]] = {}

    def add(item: dict, kind: str, page_no: int) -> None:
        label = (item.get("label") or kind).lower()
        if kind == "tables":
            etype = "table"
        elif kind == "pictures":
            etype = "image_caption"
        elif "header" in label:
            etype = "heading"
        elif "list" in label:
            etype = "list"
        else:
            etype = "paragraph"
        per_page_inputs.setdefault(page_no, []).append({
            "type": etype,
            "label": label,
            "text": (item.get("text") or "").strip(),
            "_src": item,
        })

    # Use the shared walker — body order + group expansion + caption injection
    # + orphan recovery. Single source of truth for parse_review/chunker/this.
    pages_seq = walk_pages(raw_json)
    for page_no in sorted(pages_seq.keys()):
        for item, kind in pages_seq[page_no]:
            add(item, kind, page_no)

    # Detect repeated headers across the entire doc (need texts on every page,
    # not classifier-input shape).
    repeated = detect_repeated_headers(per_page_inputs)

    # Collect footnote markers actually used in table cells, per page. The
    # classifier uses this to promote a body paragraph like `* Ліпідонезалежні…`
    # or `1 Potential competent vector …` to ContentRole.FOOTNOTE when the
    # marker is live in a table cell on the same page (FR-QA8 structural
    # signal, 2026-05-24). Same dual-scan rule as
    # ``_iter_page_footnote_items``: punctuation markers + digit markers in
    # *terminal* positions only.
    from vetdoc.infrastructure.parsers.table_render import _DIGIT_MARKER_IN_CELL
    page_table_markers: dict[int, set[str]] = {}
    for tbl in (raw_json.get("tables") or []):
        prov = tbl.get("prov") or []
        for p in prov:
            page_no = (p or {}).get("page_no")
            if page_no is None:
                continue
            cells = (tbl.get("data") or {}).get("table_cells") or []
            markers = page_table_markers.setdefault(page_no, set())
            for cell in cells:
                ctext = (cell.get("text") or "")
                if not ctext:
                    continue
                for m in re.finditer(
                    r"([*†‡§¶]{1,4})(?=[\s.,;:!?)\]]|$)", ctext,
                ):
                    markers.add(m.group(1))
                for m in _DIGIT_MARKER_IN_CELL.finditer(ctext):
                    markers.add(m.group(1))

    classified_per_page: dict[int, list[ClassifiedElement]] = {}
    sticky: str | None = None
    for page_no in sorted(per_page_inputs.keys()):
        items = per_page_inputs[page_no]
        classified, sticky = classify_page_elements(
            items,
            page_number=page_no,
            total_pages=max(per_page_inputs.keys()),
            document_language=document_language,
            repeated_headers=repeated,
            sticky_section_role=sticky,
            page_table_markers=page_table_markers.get(page_no) or None,
        )
        classified_per_page[page_no] = classified

        # Mutate the source JSON dicts in place so parsed.json carries the role.
        for c in classified:
            src = c.original.get("_src")
            if isinstance(src, dict):
                src.update(c.as_jsonb_extra())

    # Strip the _src back-pointers from the classifier output before returning;
    # callers that look at .original shouldn't see internal plumbing.
    for items in classified_per_page.values():
        for c in items:
            c.original.pop("_src", None)

    return classified_per_page


@app.task(bind=True, queue="parsing", name="vetdoc.workers.parsing_tasks.parse_pdf")
def parse_pdf(self, document_id: str) -> dict:
    """Parse a document with Docling per-page streaming (FR-UX15),
    persist parse_pages incrementally + parse_report, flip the document
    status. Reports progress via Celery update_state and via
    ``documents.parse_progress`` heartbeat so the UI can show
    "Parsing page 387 / 1247" with each page committed in real time.

    Memory bound: ~3 GiB regardless of PDF size — Docling layout model
    stays resident (~1 GiB), per-page peak ~1 GiB, freed via gc.collect
    after each yield. Works on 50-page guidelines and 1500-page textbooks
    alike (spec §13 / FR-UX15).

    Before invoking Docling, runs ``detect_pdf_type`` to decide whether
    OCR is needed (FR-UX14) — text-PDFs skip OCR for ~10x speedup.
    """
    from vetdoc.core.pdf_classification import detect_pdf_type
    from vetdoc.infrastructure.parsers.per_page_parser import (
        cleanup_shards,
        list_existing_shards,
        load_page_shard,
        merge_per_page_raw_json,
        parse_pdf_per_page,
        write_page_shard,
    )

    settings = get_settings()
    logger.info("parse_pdf: starting document_id=%s", document_id)

    with _sync_session() as session:
        doc = session.get(DocumentORM, document_id)
        if doc is None:
            logger.error("parse_pdf: document %s not found", document_id)
            return {"document_id": document_id, "status": "missing"}

        # ── FR-UX21 (2026-05-25): resume-from-checkpoint detection ─────
        #
        # If a previous run made progress (per-page shards on disk +
        # parse_pages rows), the new run resumes from where it left off
        # instead of re-parsing from page 1. This survives crashes, OOMs,
        # Celery redeliveries, and dev-time worker restarts.
        #
        # Resume conditions (ALL must hold):
        #   1. processed/{doc_id}/per_page/ shard files exist
        #   2. parse_pages has rows for this document
        #   3. parsed.json does NOT exist (else parse is fully done already)
        processed_root = Path(settings.processed_dir).resolve() / str(doc.id)
        existing_shards = list_existing_shards(processed_root)
        existing_page_rows = set(session.execute(
            select(ParsePageORM.page_number).where(
                ParsePageORM.document_id == doc.id,
            ),
        ).scalars().all())
        final_parsed_json_exists = (processed_root / "parsed.json").exists()
        resuming = (
            len(existing_shards) > 0
            and len(existing_page_rows) > 0
            and not final_parsed_json_exists
        )

        # ── Guard: parsed.json already exists (doc fully parsed before) ─
        #
        # 2026-05-25 incident: Celery redelivered a stale parse_pdf task
        # for SAI 1h after success → new run wiped 1608 parse_pages rows
        # before we could intervene. Defense: if final parsed.json exists,
        # this is a redelivery of an already-successful task. NEVER wipe
        # existing data; just return early. User can explicitly delete
        # parsed.json + re-trigger if they want to re-parse.
        if final_parsed_json_exists and not existing_shards:
            logger.warning(
                "parse_pdf: parsed.json already exists for doc=%s, no shards → "
                "this is a stale redelivery. Skipping to prevent data wipe. "
                "If you want to re-parse, delete parsed.json first.",
                document_id,
            )
            return {
                "document_id": document_id,
                "status": "already_parsed",
                "skipped_reason": "parsed_json_exists_no_shards",
            }

        if resuming:
            # Keep parse_pages rows whose page_number matches a shard;
            # delete rows for pages whose shard is missing (so they get
            # re-parsed). Worst case ≤ 1 page wasted re-parse.
            stale_rows = existing_page_rows - set(existing_shards.keys())
            if stale_rows:
                session.execute(
                    delete(ParsePageORM).where(
                        ParsePageORM.document_id == doc.id,
                        ParsePageORM.page_number.in_(stale_rows),
                    ),
                )
                logger.info(
                    "parse_pdf: RESUMING doc=%s — dropping %d stale rows without shards",
                    document_id, len(stale_rows),
                )
            # parse_report MUST be rebuilt at end with full counts.
            session.execute(
                delete(ParseReportORM).where(ParseReportORM.document_id == doc.id),
            )
            logger.info(
                "parse_pdf: RESUMING doc=%s from %d existing shards "
                "(%d page rows kept, parse_report wiped)",
                document_id, len(existing_shards),
                len(existing_page_rows & set(existing_shards.keys())),
            )
        else:
            # Clean start: wipe everything.
            session.execute(delete(ParsePageORM).where(ParsePageORM.document_id == doc.id))
            session.execute(delete(ParseReportORM).where(ParseReportORM.document_id == doc.id))
            # Drop stale shards (orphaned from an aborted previous attempt
            # whose parsed.json never landed but parse_pages did).
            cleaned = cleanup_shards(processed_root)
            if cleaned:
                logger.info(
                    "parse_pdf: clean start — dropped %d orphaned shards", cleaned,
                )
            existing_shards = {}

        doc.status = "parsing"
        doc.error = None
        session.commit()

        try:
            # ── FR-UX14: PDF text-layer detection ──────────────────────
            #
            # pypdf check: if ≥80% of sampled pages have ≥500 chars text,
            # treat as text-PDF and skip OCR. Malformed PDF → fallback to
            # scan-PDF (OCR=True) so Docling has the safest chance.
            # On resume: reuse cached decision so do_ocr is consistent.
            if resuming and doc.parse_ocr_used is not None:
                logger.info(
                    "parse_pdf: resume — reusing cached pdf_type decision "
                    "(do_ocr=%s)", doc.parse_ocr_used,
                )
                from vetdoc.core.pdf_classification import PdfTypeDetection
                pdf_type = PdfTypeDetection(
                    pdf_type="text" if not doc.parse_ocr_used else "scan",
                    do_ocr=bool(doc.parse_ocr_used),
                    reason=doc.parse_ocr_detection_reason or "(resumed)",
                    pages_total=0, pages_sampled=0, pages_with_text=0,
                )
            else:
                pdf_type = detect_pdf_type(doc.original_path)
                doc.parse_ocr_used = pdf_type.do_ocr
                doc.parse_ocr_detection_reason = pdf_type.reason
                session.commit()
                logger.info(
                    "parse_pdf: pdf_type=%s (do_ocr=%s) — %s",
                    pdf_type.pdf_type, pdf_type.do_ocr, pdf_type.reason,
                )

            # Render PNG previews for the side-by-side review UI.
            # Runs once on the whole PDF — pdftoppm streams pages itself
            # and is memory-bounded. Skip on resume — pages dir is reused.
            pages_dir = processed_root / "pages"
            if not resuming or not pages_dir.exists():
                try:
                    render_pages(doc.original_path, pages_dir)
                except Exception as render_exc:
                    # Page rendering is non-fatal — parsing data is more valuable
                    # than thumbnails. Log and continue.
                    logger.warning(
                        "parse_pdf: page rendering failed for %s: %s",
                        document_id, render_exc,
                    )

            # ── FR-UX15: per-page streaming parse ──────────────────────
            #
            # Memory profile: ~1 GiB resident Docling model + ~1 GiB
            # per-page peak. After each yield we commit ParsePageORM
            # (heartbeat for the reconcile watchdog AND for the FR-UX12
            # progress bar) AND write per-page raw_json shard to disk.
            # Shards survive crashes — next run resumes from them.
            collected_pages_raw: list[dict] = []
            # Load shards from resumed run into the in-memory list first
            # so the final merge sees all pages in order.
            if resuming:
                for page_no in sorted(existing_shards.keys()):
                    collected_pages_raw.append(load_page_shard(existing_shards[page_no]))
                logger.info(
                    "parse_pdf: loaded %d raw_json shards from disk", len(collected_pages_raw),
                )
            parsed_pages_list: list = []  # ParsedPage instances for QA
            pages_ok = pages_warning = pages_error = 0
            total_pages = 0
            # Track which pages already had ParsePageORM rows kept from
            # the resumed run — don't re-insert them or recount.
            kept_page_rows = existing_page_rows & set(existing_shards.keys())

            def _progress_callback(current: int, total: int) -> None:
                nonlocal total_pages
                total_pages = total
                percent = int(current / total * 100) if total > 0 else 0
                self.update_state(
                    state="PROGRESS",
                    meta={"current": current, "total": total, "percent": percent},
                )

            for per_page in parse_pdf_per_page(
                doc.original_path,
                do_ocr=pdf_type.do_ocr,
                ocr_langs=settings.tesseract_langs,
                progress_callback=_progress_callback,
                skip_pages=set(existing_shards.keys()),
            ):
                page_no = per_page.page_no

                if per_page.error is not None:
                    # FR-UX17 — page-level failure isolation. Mark this
                    # page errored, persist a placeholder ParsePageORM
                    # row, and continue to the next page.
                    logger.warning(
                        "parse_pdf: page %d failed (doc=%s): %s",
                        page_no, document_id, per_page.error,
                    )
                    session.add(ParsePageORM(
                        document_id=doc.id,
                        page_number=page_no,
                        status="error",
                        ocr_used=pdf_type.do_ocr,
                        ocr_confidence=None,
                        text_length=0,
                        elements_count={},
                        warnings=[per_page.error],
                        content_classification={},
                    ))
                    pages_error += 1
                else:
                    page = per_page.parsed_page
                    parsed_pages_list.append(page)
                    collected_pages_raw.append(per_page.raw_json)

                    # FR-UX21 — persist per-page raw_json shard for resume.
                    # Atomic write (tmp + rename) so crash mid-write doesn't
                    # corrupt a previously valid shard.
                    try:
                        write_page_shard(processed_root, page_no, per_page.raw_json)
                    except Exception as shard_exc:  # noqa: BLE001
                        # Shard write failure is non-fatal: parsing continues
                        # but resume capability degrades for this page. Log
                        # so we notice in production.
                        logger.warning(
                            "parse_pdf: shard write failed page=%d doc=%s: %s",
                            page_no, document_id, shard_exc,
                        )

                    status_str, warnings = run_page_checks(
                        page_number=page.page_number,
                        text=page.text,
                        ocr_used=page.ocr_used,
                        ocr_confidence=page.ocr_confidence,
                        elements=page.elements,
                        document_language=str(doc.language),
                    )
                    if status_str == "ok":
                        pages_ok += 1
                    elif status_str == "warning":
                        pages_warning += 1
                    else:
                        pages_error += 1

                    session.add(ParsePageORM(
                        document_id=doc.id,
                        page_number=page.page_number,
                        status=status_str,
                        ocr_used=page.ocr_used,
                        ocr_confidence=page.ocr_confidence,
                        text_length=len(page.text),
                        elements_count=count_elements(page.elements),
                        warnings=warnings,
                        # Classifier runs after merge — fill in below.
                        content_classification={},
                    ))

                # FR-UX12 heartbeat — write every page (not every N) since
                # per-page parsing means each iteration is a real unit of
                # work the curator can see progress on.
                percent = int(page_no / total_pages * 100) if total_pages > 0 else 0
                doc.parse_progress = {
                    "current": page_no,
                    "total": total_pages,
                    "percent": percent,
                    "updated_at": __import__("datetime").datetime.now(
                        __import__("datetime").timezone.utc,
                    ).isoformat(),
                }
                session.commit()

            # ── FR-UX16: aggregate per-page raw_json ───────────────────
            #
            # Merge into one document-wide raw_json with consistent
            # self_ref + $ref numbering. Down-stream code (classifier,
            # chunker, parse_review API) sees the same shape as before.
            merged_raw_json = merge_per_page_raw_json(collected_pages_raw)

            # Apply user-defined correction rules BEFORE the classifier
            # so any label mutation (e.g. picture → document_index) is
            # visible to the role assignment downstream.
            rule_stats = apply_rules_to_document(merged_raw_json, session)
            if rule_stats["items_mutated"]:
                logger.info(
                    "parse_pdf: correction rules mutated %d items "
                    "across %d active rules",
                    rule_stats["items_mutated"], rule_stats["rules_applied"],
                )

            # Run content classifier on the MERGED raw_json so sticky-
            # section state (TOC detection, repeated-header propagation)
            # works across pages — same behaviour as the pre-§13 wrapper.
            classified_per_page = _classify_raw_json(
                merged_raw_json, document_language=str(doc.language),
            )

            # Backfill ParsePageORM.content_classification with the
            # per-page classifier summary now that we have it.
            existing_pages = session.execute(
                select(ParsePageORM).where(ParsePageORM.document_id == doc.id),
            ).scalars().all()
            for ppage in existing_pages:
                ppage.content_classification = page_classification_summary(
                    classified_per_page.get(ppage.page_number, [])
                )

            # Persist the raw Docling output (now enriched with content_role)
            # for debugging / chunker reuse.
            processed_root.mkdir(parents=True, exist_ok=True)
            parsed_json_str = json.dumps(
                merged_raw_json, ensure_ascii=False, indent=2,
            )
            (processed_root / "parsed.json").write_text(
                parsed_json_str, encoding="utf-8",
            )
            # Pristine snapshot — region-hint re-apply restores from this so
            # adding/removing hints is declarative (state = snapshot + hints).
            (processed_root / "parsed.original.json").write_text(
                parsed_json_str, encoding="utf-8",
            )
            full_md = "\n\n".join(p.markdown for p in parsed_pages_list)
            (processed_root / "full.md").write_text(full_md, encoding="utf-8")
            doc.processed_path = str(processed_root)

            session.flush()

            # Document-wide checks + report
            all_elements = [e for p in parsed_pages_list for e in p.elements]
            doc_checks = run_document_checks(
                pdf_page_count=total_pages,
                parsed_page_count=total_pages,
                all_elements=all_elements,
                document_language=str(doc.language),
            )
            # Add classifier roll-up to the same checks JSONB.
            doc_checks["content_classification"] = summarize_classification(
                classified_per_page
            )
            elements_summary = summarize_elements(all_elements)

            session.add(
                ParseReportORM(
                    document_id=doc.id,
                    total_pages=total_pages,
                    pages_ok=pages_ok,
                    pages_warning=pages_warning,
                    pages_error=pages_error,
                    checks=doc_checks,
                    elements_summary=elements_summary,
                    can_approve=(pages_error == 0),
                    blocking_errors=pages_error,
                )
            )

            doc.status = "parsed"
            session.commit()

            # FR-UX21 — final parsed.json written, parse_pages persisted,
            # status=parsed. Per-page shards no longer needed (parsed.json
            # supersedes). Clean up to free disk space.
            try:
                cleaned = cleanup_shards(processed_root)
                if cleaned:
                    logger.info(
                        "parse_pdf: cleaned %d per-page shards (success)", cleaned,
                    )
            except Exception as cleanup_exc:  # noqa: BLE001 — non-fatal
                logger.warning(
                    "parse_pdf: shard cleanup failed (non-fatal): %s", cleanup_exc,
                )

            # Phase 5 — pre-flight cost gate before LLM curator enqueue
            # (INV-9 cost-gate principle). Estimate is computed from the
            # known page count, written to documents.llm_cost_estimate_usd,
            # and used to decide between auto-enqueue / skip with reason.
            # NO Bedrock call happens here — estimator is a pure function.
            _enqueue_llm_curator_if_allowed(session, doc, total_pages)
            session.commit()

            logger.info(
                "parse_pdf: done document_id=%s pages=%d ok=%d warning=%d error=%d",
                document_id, total_pages, pages_ok, pages_warning, pages_error,
            )
            return {
                "document_id": document_id,
                "status": "parsed",
                "total_pages": total_pages,
                "pages_ok": pages_ok,
                "pages_warning": pages_warning,
                "pages_error": pages_error,
            }

        except Exception as exc:
            logger.exception("parse_pdf failed for %s", document_id)
            session.rollback()
            # Re-fetch doc in fresh transaction to record the failure.
            doc2 = session.get(DocumentORM, document_id)
            if doc2 is not None:
                doc2.status = "failed"
                doc2.error = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[:2000]}"
                session.commit()
            raise


@app.task(bind=True, queue="parsing", name="vetdoc.workers.parsing_tasks.chunk_document")
def chunk_document(self, document_id: str) -> dict:
    """Async chunking for documents above CHUNKING_SYNC_PAGE_THRESHOLD.

    Implementation lands with the chunker; for now we keep the task signature
    so the API can enqueue without import errors.
    """
    logger.info("chunk_document stub invoked for document_id=%s", document_id)
    return {"document_id": document_id, "status": "stub"}


def _bbox_overlap_ratio(a: dict, b: dict) -> float:
    """Intersection area divided by min(area(a), area(b)). 0 if no overlap.

    Asymmetric on purpose — we want "this user-drawn box covers most of the
    old element" OR "this old element is mostly contained by the user's box"
    to both trigger suppression. Pure IoU would miss the case where the
    user draws a much larger box than Docling's tight bbox.

    Both bboxes are BOTTOMLEFT-origin (t > b).
    """
    al, at, ar, ab = float(a["l"]), float(a["t"]), float(a["r"]), float(a["b"])
    bl, bt, br, bb = float(b["l"]), float(b["t"]), float(b["r"]), float(b["b"])
    ix = max(0.0, min(ar, br) - max(al, bl))
    iy = max(0.0, min(at, bt) - max(ab, bb))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    area_a = max(0.0, (ar - al)) * max(0.0, (at - ab))
    area_b = max(0.0, (br - bl)) * max(0.0, (bt - bb))
    smaller = min(area_a, area_b)
    return inter / smaller if smaller > 0 else 0.0


def _suppress_overlapping_elements(
    parsed: dict,
    page_no: int,
    new_bbox: dict,
    new_self_ref: str,
    *,
    threshold: float = 0.5,
) -> list[dict]:
    """Mutate parsed.json: mark every existing element on `page_no` whose
    bbox overlaps `new_bbox` ≥ threshold as replaced by `new_self_ref`.

    Replaced items get `reviewer_replaced_by=<new_self_ref>` — the walker
    treats this as "skip entirely" (not visible in side-by-side, not
    chunked, not eligible for orphan recovery).

    Returns a list of suppression records (each: self_ref, label, ratio,
    text preview).
    """
    suppressed: list[dict] = []
    now_iso = __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc
    ).isoformat()
    for pool_name in ("texts", "tables", "pictures"):
        for item in parsed.get(pool_name) or []:
            # Skip items already replaced (anchor would dangle otherwise) and
            # the new element itself (created after this loop runs anyway).
            if item.get("reviewer_replaced_by"):
                continue
            if item.get("self_ref") == new_self_ref:
                continue
            prov = (item.get("prov") or [{}])[0]
            if prov.get("page_no") != page_no:
                continue
            bbox = prov.get("bbox") or {}
            if not all(k in bbox for k in ("l", "t", "r", "b")):
                continue
            ratio = _bbox_overlap_ratio(bbox, new_bbox)
            if ratio < threshold:
                continue
            item["reviewer_replaced_by"] = new_self_ref
            item["reviewer_replaced_at"] = now_iso
            # Keep this for the chunker's existing inclusion-toggle filter —
            # belt-and-braces: even if the walker change is reverted, chunks
            # still won't see suppressed items.
            item["reviewer_include_in_chunks"] = False
            suppressed.append({
                "self_ref": item.get("self_ref"),
                "label": item.get("label"),
                "overlap_ratio": round(ratio, 3),
                "text_preview": ((item.get("text") or "").strip())[:60],
            })
    return suppressed


def _insert_ref_at_position(
    parsed: dict,
    new_ref: str,
    anchor_self_refs: list[str],
) -> int:
    """Insert `new_ref` into `body.children` at the position of the FIRST
    anchor_self_ref found. Returns the insertion index (0 if none found,
    in which case the ref is prepended; -1 means appended at the end).

    Why at-first not at-last: reader sees text top-to-bottom. The replaced
    block visually starts where the first old element was, so the new
    element belongs there. After this, the old refs remain in body.children
    but the walker skips them (reviewer_replaced_by check).
    """
    body = parsed.setdefault("body", {"children": []})
    children = body.setdefault("children", [])
    if not anchor_self_refs:
        children.append({"$ref": new_ref})
        return -1
    anchor_set = set(anchor_self_refs)
    for i, child in enumerate(children):
        if (child or {}).get("$ref") in anchor_set:
            children.insert(i, {"$ref": new_ref})
            return i
    # No anchor in body.children (could happen for items that were only
    # orphans). Fall back to append.
    children.append({"$ref": new_ref})
    return -1


@app.task(bind=True, queue="parsing", name="vetdoc.workers.parsing_tasks.reparse_region")
def reparse_region(
    self,
    document_id: str,
    page_no: int,
    bbox: dict,
    expected_type: str,
    processing_mode: str = "auto",
    replace_overlapping: bool = True,
) -> dict:
    """Re-process a user-drawn region on a page.

    Modes:
      - "ocr_only"  → run tesseract on the PNG crop (eng+ukr)
      - "vlm_describe" → AWS Bedrock VLM (uses BedrockVLMClient) — best for
        flowcharts, charts, microscopy that Tesseract can't read
      - "auto" → vlm_describe if expected_type in {flowchart,chart,picture},
        else ocr_only

    Side effect: appends a NEW element to parsed.json[texts] with the
    reviewer-supplied bbox + label + the extracted text. The reviewer can
    use the inclusion toggle / type override afterwards to suppress the
    original mis-extracted element.
    """
    import shutil
    import subprocess
    import tempfile

    from vetdoc.infrastructure.vlm.bedrock_client import (
        VLMClientError,
        VLMDisabledError,
        build_client_from_settings,
    )
    from vetdoc.infrastructure.vlm.image_crop import CropError, crop_bbox
    from vetdoc.infrastructure.vlm.prompts import SYSTEM_PROMPT, get_prompt_for_kind

    settings = get_settings()
    logger.info(
        "reparse_region: doc=%s page=%d expected=%s mode=%s",
        document_id, page_no, expected_type, processing_mode,
    )

    # 1. Crop the region from the cached page PNG.
    try:
        crop = crop_bbox(
            settings.processed_dir, document_id, page_no, bbox,
        )
    except CropError as exc:
        raise RuntimeError(f"crop failed: {exc}") from exc

    # 2a. Auto-detect (specs/phase-1-structured-content step-1+step-2 flow).
    # When the curator picks "Auto-detect" we run a cheap classification VLM
    # call first, then fall through to the existing dispatch with the
    # classified type. Soft fallback to "picture" for low-confidence / unknown.
    classifier_meta: dict = {}
    if expected_type == "auto":
        client_for_classify = build_client_from_settings(settings)
        try:
            cls = client_for_classify.classify_region(
                crop, system_prompt=SYSTEM_PROMPT,
            )
        except (VLMDisabledError, VLMClientError) as exc:
            raise RuntimeError(f"auto-detect (Step 1): {exc}") from exc
        classified_kind = cls["kind"]
        confidence = cls["confidence"]
        if confidence == "low" or classified_kind == "unknown":
            # Fall back to narrative-only picture path
            expected_type = "picture"
        else:
            expected_type = classified_kind
        classifier_meta = {
            "auto_classified_as": expected_type,
            "auto_confidence": confidence,
            "auto_reason": cls.get("reason"),
            "auto_classifier_cost_usd": cls["_meta"]["cost_usd"],
            "auto_classifier_input_tokens": cls["_meta"]["input_tokens"],
            "auto_classifier_output_tokens": cls["_meta"]["output_tokens"],
        }
        logger.info(
            "reparse_region auto-detect: classified as %s (%s confidence)",
            expected_type, confidence,
        )

    # 2. Resolve processing mode.
    if processing_mode == "auto":
        # FR-QA11 (2026-05-24): tables go through VLM with the `table_image`
        # prompt, which produces a GFM Markdown table and INLINEs footnotes
        # into the cell where the marker appears. Previously tables defaulted
        # to OCR (tesseract on the crop), which gave a flat paragraph and
        # broke footnote unfold for any reparsed table region. OCR remains
        # available as an explicit choice for environments without VLM
        # (VLM_ENABLED=false) by passing processing_mode="ocr_only".
        vlm_types = {
            "flowchart", "chart", "picture", "diagram",
            "procedure", "matrix", "conditional_dosing",
            "differential", "correlation", "life_cycle",
            "geographic_distribution",
            "table",
        }
        if expected_type in vlm_types:
            processing_mode = "vlm_describe"
        else:
            processing_mode = "ocr_only"

    extracted_text = ""
    extra_meta: dict = {}

    if processing_mode == "ocr_only":
        if shutil.which("tesseract") is None:
            raise RuntimeError("tesseract CLI not found in PATH")
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            crop.save(tmp.name, format="PNG")
            tmp_path = tmp.name
        try:
            proc = subprocess.run(
                ["tesseract", tmp_path, "stdout", "-l", settings.tesseract_langs],
                check=False, capture_output=True, text=True, timeout=60,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"tesseract rc={proc.returncode}: {proc.stderr[:200]}"
                )
            extracted_text = (proc.stdout or "").strip()
            extra_meta = {"processor": "tesseract", "langs": settings.tesseract_langs}
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    elif processing_mode == "vlm_describe":
        client = build_client_from_settings(settings)
        # Map user-facing element types to structured-content kinds. When a
        # match exists, route through describe_structured so the VLM is
        # prompted with the kind-specific schema and the chunker can build
        # master+children chunks. `flowchart` is mapped to `decision_tree`
        # — the canonical kind name (curators say "flowchart"; the data
        # model says "decision_tree").
        # See specs/phase-1-structured-content/spec.md §FR-SC1.
        from vetdoc.infrastructure.vlm.bedrock_client import VLMResult
        STRUCTURED_TYPE_TO_KIND = {
            "flowchart": "decision_tree",
            "procedure": "procedure",
            "matrix": "matrix",
            "conditional_dosing": "conditional_dosing",
            "differential": "differential",
            "correlation": "correlation",
            "life_cycle": "life_cycle",
            "geographic_distribution": "geographic_distribution",
        }
        sc_kind = STRUCTURED_TYPE_TO_KIND.get(expected_type)
        try:
            if sc_kind:
                result = client.describe_structured(
                    crop, kind=sc_kind, system_prompt=SYSTEM_PROMPT,
                )
            else:
                prompt = get_prompt_for_kind(expected_type)
                result = client.describe_image(
                    crop, prompt, system_prompt=SYSTEM_PROMPT,
                )
        except (VLMDisabledError, VLMClientError) as exc:
            raise RuntimeError(f"VLM: {exc}") from exc
        extracted_text = result.description
        extracted_structure: dict | None = result.structure  # None on narrative-only or soft-fallback
        extra_meta = {
            "processor": "bedrock_vlm",
            "model_id": result.model_id,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cost_usd": result.cost_usd,
        }
        if sc_kind:
            extra_meta["requested_kind"] = sc_kind
            extra_meta["got_structure"] = extracted_structure is not None
    else:
        raise RuntimeError(f"unknown processing_mode: {processing_mode}")

    if not extracted_text:
        raise RuntimeError("no text extracted from region")

    # If auto-detect was used, fold the classifier metadata into reparse_meta
    # so the audit trail captures both calls (classification + extraction).
    if classifier_meta:
        extra_meta.update(classifier_meta)

    # 3. Append new element to parsed.json. Two paths:
    #    - structured (VLM returned a usable structure) → write as PICTURE with
    #      vlm_description.structure so chunker can build master+children
    #    - everything else → write as TEXT (legacy path)
    processed_root = Path(settings.processed_dir).resolve() / document_id
    parsed_path = processed_root / "parsed.json"
    parsed = json.loads(parsed_path.read_text(encoding="utf-8"))

    use_picture_path = (
        processing_mode == "vlm_describe"
        and locals().get("extracted_structure") is not None
    )

    if use_picture_path:
        pictures = parsed.setdefault("pictures", [])
        next_idx = len(pictures)
        self_ref = f"#/pictures/{next_idx}"
    else:
        texts = parsed.setdefault("texts", [])
        next_idx = len(texts)
        self_ref = f"#/texts/{next_idx}"

    # 4. (default behavior) Suppress old elements whose bbox overlaps the
    #    new region — that is the reviewer's intent when they re-parse a
    #    region: "this old recognition was wrong, use the new one instead".
    suppressed: list[dict] = []
    if replace_overlapping:
        suppressed = _suppress_overlapping_elements(
            parsed, page_no, bbox, new_self_ref=self_ref,
        )

    if use_picture_path:
        new_element = {
            "self_ref": self_ref,
            "label": expected_type,  # e.g. "flowchart"
            "caption_text": "",  # no caption — VLM-generated entry
            "captions": [],
            "prov": [{
                "page_no": page_no,
                "bbox": {**bbox, "coord_origin": "BOTTOMLEFT"},
            }],
            # The chunker reads vlm_description.structure here. Sprint 2 path.
            "vlm_description": {
                "text": extracted_text,
                "structure": locals().get("extracted_structure"),
            },
            "reviewer_override": True,
            "reviewer_inserted": True,
            "reparse_meta": extra_meta,
        }
        pictures.append(new_element)
    else:
        new_element = {
            "self_ref": self_ref,
            "label": expected_type,
            "text": extracted_text,
            "prov": [{
                "page_no": page_no,
                "bbox": {**bbox, "coord_origin": "BOTTOMLEFT"},
                "charspan": [0, len(extracted_text)],
            }],
            # Both flags are set: reviewer_override is the surface signal the
            # UI checks ("show amber badge"); reviewer_inserted is the audit
            # marker used by the suppression logic to avoid clobbering itself
            # when the same region is re-parsed again.
            "reviewer_override": True,
            "reviewer_inserted": True,
            "reparse_meta": extra_meta,
        }
        texts.append(new_element)

    # Insert the new ref into body.children AT THE POSITION OF THE FIRST
    # suppressed element so reading order is preserved. The old refs stay
    # in body.children, but the walker skips them via reviewer_replaced_by.
    # If nothing was suppressed (replace_overlapping=False or zero overlap),
    # fall back to appending at the end.
    anchor_refs = [s["self_ref"] for s in suppressed if s.get("self_ref")]
    insert_idx = _insert_ref_at_position(parsed, self_ref, anchor_refs)

    parsed_path.write_text(
        json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8",
    )

    logger.info(
        "reparse_region: doc=%s page=%d added %s (%d chars), suppressed %d overlapping, body insert_idx=%s",
        document_id, page_no, self_ref, len(extracted_text), len(suppressed), insert_idx,
    )

    return {
        "document_id": document_id,
        "page_no": page_no,
        "bbox": bbox,
        "self_ref": self_ref,
        "label": expected_type,
        "text_preview": extracted_text[:200],
        "text_length": len(extracted_text),
        "processing_mode": processing_mode,
        "suppressed_count": len(suppressed),
        "suppressed_elements": suppressed,
        "body_insert_index": insert_idx,
        **extra_meta,
    }


def _replay_cached_region_hint(parsed: dict, hint: dict, page_no: int) -> dict | None:
    """Re-apply a single region_hint to parsed.json using its cached VLM/OCR
    result. Skips hints without a cache (no extracted_text to use).

    Used by apply_region_hints to restore inserts from OTHER pages' hints
    that would otherwise be wiped when parsed.json is rebuilt from snapshot.
    Returns a summary dict on success, or None if no cache was usable.
    """
    cached = hint.get("cached_result")
    if not cached:
        return None
    bbox = hint.get("bbox") or {}
    extracted_text = cached.get("extracted_text") or ""
    extracted_structure = cached.get("extracted_structure")
    extra_meta = dict(cached.get("extra_meta") or {})
    extra_meta["cache_hit"] = True
    expected_type = cached.get("expected_type") or hint.get("expected_type") or "paragraph"
    mode = cached.get("mode") or hint.get("processing_mode") or "ocr_only"
    if not extracted_text:
        return None

    texts = parsed.setdefault("texts", [])
    use_picture_path = (
        mode == "vlm_describe" and extracted_structure is not None
    )
    if use_picture_path:
        pictures = parsed.setdefault("pictures", [])
        new_self_ref = f"#/pictures/{len(pictures)}"
    else:
        new_self_ref = f"#/texts/{len(texts)}"

    suppressed = _suppress_overlapping_elements(
        parsed, page_no, bbox, new_self_ref=new_self_ref,
    )

    if use_picture_path:
        new_element = {
            "self_ref": new_self_ref,
            "label": expected_type,
            "caption_text": "",
            "captions": [],
            "prov": [{
                "page_no": page_no,
                "bbox": {**bbox, "coord_origin": "BOTTOMLEFT"},
            }],
            "vlm_description": {
                "text": extracted_text,
                "structure": extracted_structure,
            },
            "reviewer_override": True,
            "reviewer_inserted": True,
            "from_hint_id": hint.get("hint_id"),
            "reparse_meta": extra_meta,
        }
        parsed["pictures"].append(new_element)
    else:
        new_element = {
            "self_ref": new_self_ref,
            "label": expected_type,
            "text": extracted_text,
            "prov": [{
                "page_no": page_no,
                "bbox": {**bbox, "coord_origin": "BOTTOMLEFT"},
                "charspan": [0, len(extracted_text)],
            }],
            "reviewer_override": True,
            "reviewer_inserted": True,
            "from_hint_id": hint.get("hint_id"),
            "reparse_meta": extra_meta,
        }
        texts.append(new_element)
    anchor_refs = [s["self_ref"] for s in suppressed if s.get("self_ref")]
    _insert_ref_at_position(parsed, new_self_ref, anchor_refs)
    return {
        "self_ref": new_self_ref,
        "suppressed": len(suppressed),
    }


def _replay_other_pages_region_hints(
    parsed: dict, session, document_id: str, exclude_page_no: int,
) -> dict:
    """Replay ALL cached region_hints from pages other than `exclude_page_no`
    onto parsed.json. Updates each page's element_overrides in-place to mark
    `applied=True` with the new self_ref.

    Without this, every apply_region_hints call silently wipes the
    user's re-parsed flowcharts/tables on other pages — they're gone from
    parsed.json but the DB still thinks they're applied. Symptom: user
    spent days re-parsing 31 schemes across 15 pages, then a single
    apply on page 26 wiped 30 of them from parsed.json.
    """
    from sqlalchemy import select as _select
    import copy as _copy

    from vetdoc.infrastructure.db.models import ParsePageORM

    rows = session.execute(
        _select(ParsePageORM).where(
            ParsePageORM.document_id == document_id,
            ParsePageORM.page_number != exclude_page_no,
        )
    ).scalars().all()

    # Gather (page_no, hint, page_orm) globally and sort by created_at so
    # suppression order matches the original sequence.
    candidates: list[tuple[int, dict, "ParsePageORM"]] = []
    deep_overrides: dict[int, list[dict]] = {}
    for row in rows:
        ov = _copy.deepcopy(row.element_overrides or [])
        deep_overrides[row.page_number] = ov
        for h in ov:
            if h.get("override_type") != "region_hint":
                continue
            candidates.append((row.page_number, h, row))

    candidates.sort(key=lambda t: t[1].get("created_at") or "")

    restored = skipped = 0
    for pn, hint, _row in candidates:
        # Reset applied tracking (we're re-running)
        hint["applied"] = False
        hint["applied_at"] = None
        hint["result_self_ref"] = None
        hint["suppressed_count"] = None
        hint["error"] = None

        res = _replay_cached_region_hint(parsed, hint, pn)
        if res is None:
            skipped += 1
            continue

        hint["applied"] = True
        hint["applied_at"] = __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ).isoformat()
        hint["result_self_ref"] = res["self_ref"]
        hint["suppressed_count"] = res["suppressed"]
        restored += 1

    # Persist mutated overrides back to each page row
    for row in rows:
        row.element_overrides = deep_overrides[row.page_number]

    return {"restored_from_other_pages": restored, "skipped_uncached": skipped}


def _collect_all_document_overrides(session, document_id: str) -> list[dict]:
    """Return the concatenated element_overrides arrays from every parse_pages
    row of a document, sorted by created_at across pages.

    apply_region_hints rewrites the GLOBAL parsed.json file but only sees
    one page's overrides locally — so non-region replays need to pull from
    every page to avoid silently wiping the reviewer's work elsewhere.
    """
    from sqlalchemy import select as _select

    from vetdoc.infrastructure.db.models import ParsePageORM

    rows = session.execute(
        _select(ParsePageORM.element_overrides).where(
            ParsePageORM.document_id == document_id,
        )
    ).all()
    out: list[dict] = []
    for (overrides_json,) in rows:
        if overrides_json:
            out.extend(overrides_json)
    out.sort(key=lambda o: (o.get("created_at") or ""))
    return out


def _replay_metadata_overrides(parsed: dict, overrides: list[dict]) -> dict:
    """Re-apply inclusion_toggle + type_change overrides onto a freshly-loaded
    parsed.json (in-place).

    Why this exists: apply_region_hints rebuilds parsed.json from the pristine
    snapshot (parsed.original.json) every time it runs, which used to wipe ALL
    reviewer overrides — including the Include/Exclude toggles the user
    painstakingly clicked across 42 pages. Region_hints are replayed by their
    own pipeline; this function covers the OTHER two override types that live
    only on the parse_pages.element_overrides JSONB list.

    Matching is by ``self_ref`` (stable across replays). For each
    (self_ref, override_type) the LATEST record wins — the array is
    append-only so the user's most recent toggle is always at the end.

    Items that no longer exist in parsed.json (e.g. replaced by a region_hint
    that swallowed them) are silently skipped — the override is stale by
    construction.
    """
    ref_to_item: dict[str, dict] = {}
    for kind in ("texts", "tables", "pictures"):
        for item in parsed.get(kind) or []:
            sr = item.get("self_ref")
            if sr:
                ref_to_item[sr] = item

    latest: dict[tuple[str, str], dict] = {}
    for o in overrides:
        ot = o.get("override_type")
        if ot not in ("inclusion_toggle", "type_change"):
            continue
        sr = o.get("self_ref")
        if not sr:
            continue
        key = (sr, ot)
        created = o.get("created_at") or ""
        if key not in latest or created > (latest[key].get("created_at") or ""):
            latest[key] = o

    inc_applied = type_applied = skipped = 0
    for (sr, ot), record in latest.items():
        item = ref_to_item.get(sr)
        if item is None:
            skipped += 1
            continue
        if ot == "inclusion_toggle":
            include = record.get("include_in_chunks")
            if include is not None:
                item["reviewer_include_in_chunks"] = include
                item["reviewer_override"] = True
                inc_applied += 1
        elif ot == "type_change":
            new_label = record.get("new_value")
            if new_label:
                item["label"] = new_label
                item["reviewer_override"] = True
                type_applied += 1

    return {
        "inclusion_replayed": inc_applied,
        "type_replayed": type_applied,
        "skipped_stale": skipped,
    }


@app.task(bind=True, queue="parsing", name="vetdoc.workers.parsing_tasks.apply_region_hints")
def apply_region_hints(self, document_id: str, page_no: int) -> dict:
    """Process all pending region_hint records on a parse_pages row.

    Iterates in created_at order, runs OCR or VLM per hint, replaces
    overlapping elements (same logic as reparse_region). On success
    marks the hint applied=True with result_self_ref + suppressed_count.
    On failure stores the error string but moves on to the next hint.

    Returns counters for the API response.
    """
    from sqlalchemy import select as _select

    from vetdoc.infrastructure.db.models import ParsePageORM
    from vetdoc.infrastructure.vlm.bedrock_client import (
        VLMClientError,
        VLMDisabledError,
        build_client_from_settings,
    )
    from vetdoc.infrastructure.vlm.image_crop import CropError, crop_bbox
    from vetdoc.infrastructure.vlm.prompts import SYSTEM_PROMPT, get_prompt_for_kind

    settings = get_settings()
    logger.info("apply_region_hints: doc=%s page=%d starting", document_id, page_no)

    with _sync_session() as session:
        page = session.execute(
            _select(ParsePageORM).where(
                ParsePageORM.document_id == document_id,
                ParsePageORM.page_number == page_no,
            )
        ).scalar_one_or_none()
        if page is None:
            raise RuntimeError(f"parse_pages not found: doc={document_id} page={page_no}")

        # Deep-copy so dict mutations land on fresh objects — SQLAlchemy only
        # detects column-level changes, not in-place dict mutation of JSONB.
        import copy as _copy
        overrides = _copy.deepcopy(page.element_overrides or [])

        # Declarative replay: collect every region_hint (not just unapplied),
        # sort by created_at, then rebuild from the pristine snapshot. This
        # makes the page state a deterministic function of the hint list —
        # adding/removing/editing a hint always produces the same result.
        all_hints = sorted(
            [h for h in overrides if h.get("override_type") == "region_hint"],
            key=lambda h: h.get("created_at") or "",
        )

        # Reset every hint's applied state — we're re-running them all.
        # IMPORTANT: do NOT clear `cached_result`. Hints are immutable from
        # the user's side (only add/delete, no PATCH) so a previously-cached
        # VLM/OCR output is still valid for this exact bbox+type+mode combo.
        # Without this, adding hint #31 on a 30-hint page re-invokes VLM 31×
        # for ZERO new information (N² pain on big books).
        for h in all_hints:
            h["applied"] = False
            h["applied_at"] = None
            h["result_self_ref"] = None
            h["suppressed_count"] = None
            h["error"] = None

        # Load the pristine Docling output. Fallback to current parsed.json
        # for documents parsed before this feature shipped (no snapshot).
        processed_root = Path(settings.processed_dir).resolve() / document_id
        parsed_path = processed_root / "parsed.json"
        snapshot_path = processed_root / "parsed.original.json"
        source_path = snapshot_path if snapshot_path.exists() else parsed_path
        parsed = json.loads(source_path.read_text(encoding="utf-8"))
        texts = parsed.setdefault("texts", [])

        if not all_hints:
            # No region hints on THIS page. Still need a full restore:
            # 1) replay every OTHER page's cached region_hints
            # 2) replay all inclusion / type overrides from EVERY page
            # Without this, apply on a hint-less page wipes all the other
            # pages' re-parsed schemes from parsed.json.
            region_stats = _replay_other_pages_region_hints(
                parsed, session, document_id, exclude_page_no=page_no,
            )
            all_overrides = _collect_all_document_overrides(session, document_id)
            meta_stats = _replay_metadata_overrides(parsed, all_overrides)
            parsed_path.write_text(
                json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8",
            )
            page.element_overrides = overrides
            session.commit()
            return {
                "applied": 0, "failed": 0, "total_hints": 0,
                **region_stats,
                **meta_stats,
            }

        # Iterate ALL hints (not just unapplied — we reset above).
        pending = list(enumerate(all_hints))

        # Lazy-init VLM client only if any hint asks for it.
        vlm_client = None
        applied = failed = 0
        results: list[dict] = []

        for idx_in_overrides, hint in pending:
            bbox = hint.get("bbox") or {}
            expected_type = hint.get("expected_type") or "paragraph"
            mode = hint.get("processing_mode") or "auto"

            # ── Cache short-circuit ─────────────────────────────────────────
            # If this hint already has a cached VLM/OCR result from a previous
            # replay, skip the expensive part and jump straight to insertion.
            # Cache is populated below on the first successful run; subsequent
            # replays (triggered by adding/deleting other hints on the page)
            # are essentially free.
            cached = hint.get("cached_result")
            if cached:
                extracted_text = cached.get("extracted_text") or ""
                extracted_structure = cached.get("extracted_structure")
                extra_meta = dict(cached.get("extra_meta") or {})
                extra_meta["cache_hit"] = True
                # Auto-detect was resolved on the first run; reuse that
                # resolved type/mode so suppression + path selection match.
                resolved_type = cached.get("expected_type")
                resolved_mode = cached.get("mode")
                if resolved_type:
                    expected_type = resolved_type
                if resolved_mode:
                    mode = resolved_mode
                use_picture_path = (
                    mode == "vlm_describe" and extracted_structure is not None
                )
                if use_picture_path:
                    pictures = parsed.setdefault("pictures", [])
                    next_idx_pic = len(pictures)
                    new_self_ref = f"#/pictures/{next_idx_pic}"
                else:
                    next_idx = len(texts)
                    new_self_ref = f"#/texts/{next_idx}"

                suppressed = _suppress_overlapping_elements(
                    parsed, page_no, bbox, new_self_ref=new_self_ref,
                )

                if use_picture_path:
                    new_element = {
                        "self_ref": new_self_ref,
                        "label": expected_type,
                        "caption_text": "",
                        "captions": [],
                        "prov": [{
                            "page_no": page_no,
                            "bbox": {**bbox, "coord_origin": "BOTTOMLEFT"},
                        }],
                        "vlm_description": {
                            "text": extracted_text,
                            "structure": extracted_structure,
                        },
                        "reviewer_override": True,
                        "reviewer_inserted": True,
                        "from_hint_id": hint.get("hint_id"),
                        "reparse_meta": extra_meta,
                    }
                    pictures.append(new_element)
                else:
                    new_element = {
                        "self_ref": new_self_ref,
                        "label": expected_type,
                        "text": extracted_text,
                        "prov": [{
                            "page_no": page_no,
                            "bbox": {**bbox, "coord_origin": "BOTTOMLEFT"},
                            "charspan": [0, len(extracted_text)],
                        }],
                        "reviewer_override": True,
                        "reviewer_inserted": True,
                        "from_hint_id": hint.get("hint_id"),
                        "reparse_meta": extra_meta,
                    }
                    texts.append(new_element)
                anchor_refs = [
                    s["self_ref"] for s in suppressed if s.get("self_ref")
                ]
                _insert_ref_at_position(parsed, new_self_ref, anchor_refs)

                hint["applied"] = True
                hint["applied_at"] = __import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ).isoformat()
                hint["result_self_ref"] = new_self_ref
                hint["suppressed_count"] = len(suppressed)
                hint["error"] = None
                applied += 1
                results.append({
                    "hint_id": hint.get("hint_id"),
                    "self_ref": new_self_ref,
                    "suppressed": len(suppressed),
                    "cache_hit": True,
                    **{k: v for k, v in extra_meta.items() if k != "cache_hit"},
                })
                continue

            try:
                crop = crop_bbox(settings.processed_dir, document_id, page_no, bbox)
            except CropError as exc:
                hint["applied"] = False
                hint["error"] = f"crop: {exc}"
                failed += 1
                continue

            # Auto-detect (Step 1 of two-step flow). Same dispatcher as
            # reparse_region — see comments there.
            classifier_meta_hint: dict = {}
            if expected_type == "auto":
                if vlm_client is None:
                    vlm_client = build_client_from_settings(settings)
                try:
                    cls = vlm_client.classify_region(
                        crop, system_prompt=SYSTEM_PROMPT,
                    )
                except (VLMDisabledError, VLMClientError) as exc:
                    hint["applied"] = False
                    hint["error"] = f"auto-detect: {exc}"
                    failed += 1
                    continue
                classified_kind = cls["kind"]
                confidence = cls["confidence"]
                if confidence == "low" or classified_kind == "unknown":
                    expected_type = "picture"
                else:
                    expected_type = classified_kind
                classifier_meta_hint = {
                    "auto_classified_as": expected_type,
                    "auto_confidence": confidence,
                    "auto_reason": cls.get("reason"),
                    "auto_classifier_cost_usd": cls["_meta"]["cost_usd"],
                    "auto_classifier_input_tokens": cls["_meta"]["input_tokens"],
                    "auto_classifier_output_tokens": cls["_meta"]["output_tokens"],
                }

            if mode == "auto":
                # FR-QA11 (2026-05-24): tables route through VLM. See
                # reparse_region for full rationale.
                vlm_types = {
                    "flowchart", "chart", "picture", "diagram",
                    "procedure", "matrix", "conditional_dosing",
                    "differential", "correlation", "life_cycle",
                    "geographic_distribution",
                    "table",
                }
                if expected_type in vlm_types:
                    mode = "vlm_describe"
                else:
                    mode = "ocr_only"

            extracted_text = ""
            extra_meta: dict = {}
            # OCR path doesn't produce a structure; init here so the cache-write
            # below doesn't trip UnboundLocalError on the ocr_only branch.
            extracted_structure: dict | None = None
            try:
                if mode == "ocr_only":
                    import shutil
                    import subprocess
                    import tempfile
                    if shutil.which("tesseract") is None:
                        raise RuntimeError("tesseract not installed")
                    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                        crop.save(tmp.name, format="PNG")
                        tmp_path = tmp.name
                    try:
                        proc = subprocess.run(
                            ["tesseract", tmp_path, "stdout", "-l",
                             settings.tesseract_langs],
                            check=False, capture_output=True, text=True, timeout=60,
                        )
                        if proc.returncode != 0:
                            raise RuntimeError(
                                f"tesseract rc={proc.returncode}: "
                                f"{proc.stderr[:120]}"
                            )
                        extracted_text = (proc.stdout or "").strip()
                        extra_meta = {
                            "processor": "tesseract",
                            "langs": settings.tesseract_langs,
                        }
                    finally:
                        Path(tmp_path).unlink(missing_ok=True)

                elif mode == "vlm_describe":
                    if vlm_client is None:
                        vlm_client = build_client_from_settings(settings)
                    # Same dispatcher as reparse_region — structured kinds
                    # route through describe_structured.
                    STRUCTURED_TYPE_TO_KIND = {
                        "flowchart": "decision_tree",
                        "procedure": "procedure",
                        "matrix": "matrix",
                        "conditional_dosing": "conditional_dosing",
                        "differential": "differential",
                        "correlation": "correlation",
                        "life_cycle": "life_cycle",
                        "geographic_distribution": "geographic_distribution",
                    }
                    sc_kind = STRUCTURED_TYPE_TO_KIND.get(expected_type)
                    try:
                        if sc_kind:
                            r = vlm_client.describe_structured(
                                crop, kind=sc_kind, system_prompt=SYSTEM_PROMPT,
                            )
                        else:
                            prompt = get_prompt_for_kind(expected_type)
                            r = vlm_client.describe_image(
                                crop, prompt, system_prompt=SYSTEM_PROMPT,
                            )
                    except (VLMDisabledError, VLMClientError) as exc:
                        raise RuntimeError(f"VLM: {exc}") from exc
                    extracted_text = r.description
                    extracted_structure = r.structure  # None unless structured success
                    extra_meta = {
                        "processor": "bedrock_vlm",
                        "model_id": r.model_id,
                        "input_tokens": r.input_tokens,
                        "output_tokens": r.output_tokens,
                        "cost_usd": r.cost_usd,
                    }
                    if sc_kind:
                        extra_meta["requested_kind"] = sc_kind
                        extra_meta["got_structure"] = extracted_structure is not None
                else:
                    extracted_structure = None
                    raise RuntimeError(f"unknown mode: {mode}")

                if not extracted_text:
                    raise RuntimeError("empty extracted text")

                # Fold auto-detect classifier metadata into extra_meta so the
                # full Step 1 + Step 2 audit trail lands in reparse_meta.
                if classifier_meta_hint:
                    extra_meta.update(classifier_meta_hint)
            except Exception as exc:
                hint["applied"] = False
                hint["error"] = str(exc)[:240]
                failed += 1
                continue

            # Decide: write as picture (structured success) or as text (default).
            use_picture_path = (
                mode == "vlm_describe" and extracted_structure is not None
            )
            if use_picture_path:
                pictures = parsed.setdefault("pictures", [])
                next_idx_pic = len(pictures)
                new_self_ref = f"#/pictures/{next_idx_pic}"
            else:
                next_idx = len(texts)
                new_self_ref = f"#/texts/{next_idx}"

            suppressed = _suppress_overlapping_elements(
                parsed, page_no, bbox, new_self_ref=new_self_ref,
            )

            if use_picture_path:
                new_element = {
                    "self_ref": new_self_ref,
                    "label": expected_type,
                    "caption_text": "",
                    "captions": [],
                    "prov": [{
                        "page_no": page_no,
                        "bbox": {**bbox, "coord_origin": "BOTTOMLEFT"},
                    }],
                    "vlm_description": {
                        "text": extracted_text,
                        "structure": extracted_structure,
                    },
                    "reviewer_override": True,
                    "reviewer_inserted": True,
                    "from_hint_id": hint.get("hint_id"),
                    "reparse_meta": extra_meta,
                }
                pictures.append(new_element)
            else:
                new_element = {
                    "self_ref": new_self_ref,
                    "label": expected_type,
                    "text": extracted_text,
                    "prov": [{
                        "page_no": page_no,
                        "bbox": {**bbox, "coord_origin": "BOTTOMLEFT"},
                        "charspan": [0, len(extracted_text)],
                    }],
                    "reviewer_override": True,
                    "reviewer_inserted": True,
                    "from_hint_id": hint.get("hint_id"),
                    "reparse_meta": extra_meta,
                }
                texts.append(new_element)
            anchor_refs = [s["self_ref"] for s in suppressed if s.get("self_ref")]
            _insert_ref_at_position(parsed, new_self_ref, anchor_refs)

            # Mark hint applied (in-place mutation of the override record).
            hint["applied"] = True
            hint["applied_at"] = __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            ).isoformat()
            hint["result_self_ref"] = new_self_ref
            hint["suppressed_count"] = len(suppressed)
            hint["error"] = None
            # Cache the expensive part so the next replay (triggered by adding
            # / removing another hint on this page) doesn't re-invoke VLM/OCR
            # for this region. Stored AFTER success so failed VLM calls don't
            # poison the cache. Hint dict is immutable from the user side
            # (only POST/DELETE, no PATCH), so the cache stays valid until
            # the hint is deleted or the document is re-parsed.
            hint["cached_result"] = {
                "extracted_text": extracted_text,
                "extracted_structure": extracted_structure,
                "extra_meta": extra_meta,
                "expected_type": expected_type,
                "mode": mode,
            }
            applied += 1
            results.append({
                "hint_id": hint.get("hint_id"),
                "self_ref": new_self_ref,
                "suppressed": len(suppressed),
                **extra_meta,
            })

        # Replay OTHER pages' cached region_hints onto parsed.json so apply
        # on page N doesn't wipe the user's re-parsed flowcharts/tables on
        # pages M ≠ N. Then replay non-region overrides (inclusion toggles,
        # label changes) from EVERY page. Without this, every apply on one
        # page silently wipes the rest of the reviewer's work across the doc.
        region_stats = _replay_other_pages_region_hints(
            parsed, session, document_id, exclude_page_no=page_no,
        )
        all_overrides = _collect_all_document_overrides(session, document_id)
        meta_stats = _replay_metadata_overrides(parsed, all_overrides)

        # Persist parsed.json + the mutated override records (JSONB requires
        # explicit reassignment for SQLAlchemy to flush).
        parsed_path.write_text(
            json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        page.element_overrides = overrides
        session.commit()

        logger.info(
            "apply_region_hints: doc=%s page=%d applied=%d failed=%d "
            "inclusion_replayed=%d type_replayed=%d",
            document_id, page_no, applied, failed,
            meta_stats["inclusion_replayed"], meta_stats["type_replayed"],
        )
        return {
            "document_id": document_id,
            "page_no": page_no,
            "applied": applied,
            "failed": failed,
            "results": results,
            **region_stats,
            **meta_stats,
        }


@app.task(bind=True, queue="parsing", name="vetdoc.workers.parsing_tasks.describe_visual_element")
def describe_visual_element(
    self,
    document_id: str,
    picture_index: int,
    kind_override: str | None = None,
) -> dict:
    """Send a picture from parsed.json to AWS Bedrock VLM and store the
    description back into parsed.json on the same picture element.

    Side effect: mutates parsed.json[pictures][i] by adding a `vlm_description`
    object with `text` + usage metadata. The chunker reads this field via
    `application/chunk_document.py::_load_parsed_document` and inlines the
    description into the picture's chunk text.

    `kind_override` lets a reviewer force a specific prompt (e.g. classify
    something Docling marked as `photograph` as `flowchart` if they know
    better). Defaults to the Docling PictureClassificationLabel.
    """
    from vetdoc.infrastructure.vlm.bedrock_client import (
        VLMClientError,
        VLMDisabledError,
        build_client_from_settings,
    )
    from vetdoc.infrastructure.vlm.image_crop import (
        CropError,
        crop_picture,
        find_picture,
        load_parsed_json,
        picture_classification,
    )
    from vetdoc.infrastructure.vlm.prompts import SYSTEM_PROMPT, get_prompt_for_kind

    settings = get_settings()
    logger.info(
        "describe_visual_element: doc=%s pic=%d kind=%s",
        document_id, picture_index, kind_override,
    )

    parsed = load_parsed_json(settings.processed_dir, document_id)

    # Per-document call-budget check (cheap protection against runaway batch).
    described = sum(
        1 for p in parsed.get("pictures") or [] if p.get("vlm_description")
    )
    if described >= settings.vlm_max_requests_per_doc:
        raise RuntimeError(
            f"vlm_max_requests_per_doc reached ({described} ≥ "
            f"{settings.vlm_max_requests_per_doc}) for document {document_id}"
        )

    pic = find_picture(parsed, picture_index)
    classification = kind_override or picture_classification(pic)
    prompt = get_prompt_for_kind(classification)

    try:
        crop = crop_picture(parsed, pic, settings.processed_dir, document_id)
    except CropError as exc:
        raise RuntimeError(f"crop failed: {exc}") from exc

    client = build_client_from_settings(settings)
    try:
        result = client.describe_image(crop, prompt, system_prompt=SYSTEM_PROMPT)
    except (VLMDisabledError, VLMClientError) as exc:
        # Re-raise with type preserved so the API layer can return the right code.
        raise

    # Persist back into parsed.json — same file, same picture, new field.
    pic["vlm_description"] = {
        "text": result.description,
        "kind": classification,
        **{k: v for k, v in result.to_dict().items() if k != "description"},
    }

    processed_root = Path(settings.processed_dir).resolve() / document_id
    parsed_path = processed_root / "parsed.json"
    parsed_path.write_text(
        json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8",
    )

    logger.info(
        "describe_visual_element: doc=%s pic=%d done in=%d out=%d cost=$%.5f",
        document_id, picture_index, result.input_tokens, result.output_tokens, result.cost_usd,
    )
    return {
        "document_id": document_id,
        "picture_index": picture_index,
        **result.to_dict(),
    }
