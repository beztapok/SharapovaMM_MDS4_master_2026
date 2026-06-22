"""One-shot recovery: rebuild parse_pages + parse_report rows from an
existing processed/{doc_id}/parsed.json after a Celery redelivery wiped
the DB state.

Background — 2026-05-25 incident:
  * parse_pdf for Small Animal IM (28f32cd3, 1608 pages) ran 9504 sec.
  * Celery broker visibility_timeout (default 1h on Redis) elapsed during
    that, broker redelivered the same task. First task succeeded (wrote
    parsed.json + parsed.original.json + status='parsed') but the
    redelivery's first action is ``delete(ParsePageORM)`` for idempotency
    — wiping 1608 just-committed rows.
  * Recovery here: read parsed.json (which survived), re-run the classifier
    + QA checks, re-insert parse_pages + parse_report. NO Docling re-parse
    (skip the expensive part).

Usage:
  docker compose exec backend uv run python scripts/recover_parsed_from_disk.py <doc_id>
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

from vetdoc.config import get_settings
from vetdoc.infrastructure.db.models import (
    DocumentORM,
    ParsePageORM,
    ParseReportORM,
)
from vetdoc.infrastructure.parsers.content_classifier import (
    page_classification_summary,
    summarize_classification,
)
from vetdoc.infrastructure.parsers.docling_parser import (
    ParsedElement,
    ParsedPage,
)
from vetdoc.infrastructure.parsers.qa_checks import (
    count_elements,
    run_document_checks,
    run_page_checks,
    summarize_elements,
)
from vetdoc.workers.parsing_tasks import _classify_raw_json


def recover_from_parsed_json(document_id: str) -> dict:
    settings = get_settings()
    processed_root = Path(settings.processed_dir) / document_id
    parsed_path = processed_root / "parsed.json"
    if not parsed_path.exists():
        raise FileNotFoundError(f"parsed.json not found at {parsed_path}")

    print(f"[recover] loading parsed.json ({parsed_path.stat().st_size / 1024 / 1024:.1f} MB)...")
    raw = json.loads(parsed_path.read_text(encoding="utf-8"))
    print(f"[recover] raw: {len(raw.get('texts', []))} texts, "
          f"{len(raw.get('tables', []))} tables, "
          f"{len(raw.get('pictures', []))} pictures")

    # Group items by page_no from prov[0].page_no.
    per_page_items: dict[int, list[tuple[dict, str]]] = defaultdict(list)
    for pool_name in ("texts", "tables", "pictures"):
        for item in raw.get(pool_name) or []:
            for prov in item.get("prov") or []:
                page_no = (prov or {}).get("page_no")
                if isinstance(page_no, int):
                    per_page_items[page_no].append((item, pool_name))
                    break

    # Build ParsedPage list — minimal QA shape (parse_pdf doesn't store
    # the structured chunker view here, just per-page text + element count).
    parsed_pages: list[ParsedPage] = []
    for page_no in sorted(per_page_items.keys()):
        items = per_page_items[page_no]
        elements: list[ParsedElement] = []
        page_texts: list[str] = []
        for item, kind in items:
            text = (item.get("text") or "").strip()
            label = (item.get("label") or kind).lower()
            if kind == "tables":
                data = item.get("data") or {}
                elements.append(ParsedElement(
                    type="table",
                    text=text,
                    rows=data.get("num_rows"),
                    cols=data.get("num_cols"),
                ))
            elif kind == "pictures":
                cap = item.get("caption_text") or text
                elements.append(ParsedElement(type="image_caption", text=cap))
            elif "header" in label:
                elements.append(ParsedElement(
                    type="heading",
                    text=text,
                    level=int(item.get("level") or 1),
                ))
            elif text:
                elements.append(ParsedElement(type="paragraph", text=text))
            if text:
                page_texts.append(text)
        parsed_pages.append(ParsedPage(
            page_number=page_no,
            text="\n\n".join(page_texts),
            markdown="",
            elements=elements,
            ocr_used=False,  # SAI was text-PDF; recovery doesn't know per-page
            ocr_confidence=None,
        ))
    print(f"[recover] built {len(parsed_pages)} ParsedPage objects")

    # Re-run classifier on raw (mutates content_role on each item).
    # Use 'mixed' language since recovery doesn't know.
    print("[recover] running classifier...")
    classified_per_page = _classify_raw_json(raw, document_language="mixed")
    print(f"[recover] classified pages: {len(classified_per_page)}")

    # Sync session for writes (matches parsing_tasks pattern).
    engine = create_engine(settings.database_url_sync, pool_pre_ping=True)
    with Session(bind=engine, expire_on_commit=False) as session:
        doc = session.get(DocumentORM, document_id)
        if doc is None:
            raise ValueError(f"Document {document_id} not found")

        print(f"[recover] document title: {doc.title!r}")
        print(f"[recover] previous status: {doc.status}")

        # Wipe stale parse_pages + parse_report (any partial from redelivery).
        session.execute(delete(ParsePageORM).where(ParsePageORM.document_id == doc.id))
        session.execute(delete(ParseReportORM).where(ParseReportORM.document_id == doc.id))
        session.commit()

        pages_ok = pages_warning = pages_error = 0
        for page in parsed_pages:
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

            cc_summary = page_classification_summary(
                classified_per_page.get(page.page_number, []),
            )
            session.add(ParsePageORM(
                document_id=doc.id,
                page_number=page.page_number,
                status=status_str,
                ocr_used=page.ocr_used,
                ocr_confidence=page.ocr_confidence,
                text_length=len(page.text),
                elements_count=count_elements(page.elements),
                warnings=warnings,
                content_classification=cc_summary,
            ))

        session.flush()
        print(f"[recover] persisted {len(parsed_pages)} parse_pages rows")

        # Document-wide checks + report.
        all_elements = [e for p in parsed_pages for e in p.elements]
        total_pages = len(parsed_pages)
        doc_checks = run_document_checks(
            pdf_page_count=total_pages,
            parsed_page_count=total_pages,
            all_elements=all_elements,
            document_language=str(doc.language),
        )
        doc_checks["content_classification"] = summarize_classification(
            classified_per_page,
        )
        elements_summary = summarize_elements(all_elements)

        session.add(ParseReportORM(
            document_id=doc.id,
            total_pages=total_pages,
            pages_ok=pages_ok,
            pages_warning=pages_warning,
            pages_error=pages_error,
            checks=doc_checks,
            elements_summary=elements_summary,
            can_approve=(pages_error == 0),
            blocking_errors=pages_error,
        ))

        # Flip status + clear task tracking so list view / detail page
        # show the document as ready for review.
        doc.status = "parsed"
        doc.error = None
        doc.celery_task_id = None
        doc.parse_progress = {
            "current": total_pages,
            "total": total_pages,
            "percent": 100,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

        # Persist the re-run classifier output back to parsed.json so that
        # downstream consumers (parse_review UI, chunker) see the
        # content_role fields populated. _classify_raw_json mutates raw
        # in-place via _src back-pointers — write the result to disk.
        parsed_path.write_text(
            json.dumps(raw, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print("[recover] re-wrote parsed.json with classifier content_role fields")

        session.commit()
        print(f"[recover] DONE: status='parsed' set, "
              f"{pages_ok} ok / {pages_warning} warning / {pages_error} error")

        return {
            "total_pages": total_pages,
            "pages_ok": pages_ok,
            "pages_warning": pages_warning,
            "pages_error": pages_error,
        }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <document_id>", file=sys.stderr)
        sys.exit(1)
    result = recover_from_parsed_json(sys.argv[1])
    print(json.dumps(result, indent=2))
