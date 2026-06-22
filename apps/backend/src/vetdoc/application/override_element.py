"""Use case: change a parsed element's type label.

Reviewer flow:
  1. Sees an element misclassified by Docling (e.g. a TOC table marked as TABLE).
  2. Picks the right label from a dropdown — landing here via PATCH endpoint.
  3. Optionally checks "create rule" — we INSERT into `correction_rules`.

We mutate `parsed.json` in place (label + a flag `reviewer_override=true`) so
the chunker picks up the change without re-running Docling. The override is
ALSO recorded on `parse_pages.element_overrides` for audit / rule reuse.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc.config import get_settings
from vetdoc.domain.element_override import (
    DoclingLabel,
    OverrideType,
    make_override_record,
)
from vetdoc.infrastructure.db.models import (
    CorrectionRuleORM,
    ParsePageORM,
)
from vetdoc.infrastructure.parsers.document_walker import walk_pages

logger = logging.getLogger(__name__)


class OverrideError(Exception):
    """Element not found / parsed.json missing / invalid state."""


def _processed_root(document_id: UUID) -> Path:
    settings = get_settings()
    root = Path(settings.processed_dir).resolve()
    target = (root / str(document_id)).resolve()
    target.relative_to(root)  # OWASP A01 — refuse to escape
    return target


def _load_parsed(document_id: UUID) -> dict:
    parsed_path = _processed_root(document_id) / "parsed.json"
    if not parsed_path.exists():
        raise OverrideError(f"parsed.json not found for {document_id}")
    return json.loads(parsed_path.read_text(encoding="utf-8"))


def _save_parsed(document_id: UUID, data: dict) -> None:
    parsed_path = _processed_root(document_id) / "parsed.json"
    parsed_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8",
    )


def _find_element(parsed: dict, page_no: int, element_index: int) -> dict:
    """Walk pages and return the element at (page_no, element_index).

    Uses the shared `walk_pages()` so the indexing matches what the
    /pages/{n}/parsed endpoint returns.
    """
    pages_seq = walk_pages(parsed)
    items = pages_seq.get(page_no) or []
    if not 0 <= element_index < len(items):
        raise OverrideError(
            f"element_index {element_index} out of range "
            f"(page {page_no} has {len(items)} elements)"
        )
    item, _kind = items[element_index]
    return item


async def override_element_type(
    session: AsyncSession,
    *,
    document_id: UUID,
    page_no: int,
    element_index: int,
    new_label: DoclingLabel,
    reason: str = "",
    create_rule: bool = False,
    rule_description: str | None = None,
) -> dict:
    """Mutate the element's label in parsed.json and record the override.

    Returns a dict with old_label, new_label, and rule_id (or None).
    """
    parsed = _load_parsed(document_id)
    item = _find_element(parsed, page_no, element_index)

    old_label = item.get("label", "")
    if old_label == new_label.value:
        # No-op; still record for audit so the reviewer's intent is logged.
        logger.info(
            "override_element_type: doc=%s page=%d idx=%d label unchanged (%s)",
            document_id, page_no, element_index, old_label,
        )

    item["label"] = new_label.value
    item["reviewer_override"] = True
    item["reviewer_override_old_label"] = old_label
    item["reviewer_override_at"] = datetime.now(timezone.utc).isoformat()

    _save_parsed(document_id, parsed)

    # Optionally create a correction rule for future docs.
    rule_id: str | None = None
    if create_rule:
        text = (item.get("text") or "").strip()[:120]
        rule = CorrectionRuleORM(
            source_document_id=document_id,
            source_page_no=page_no,
            source_element_index=element_index,
            condition={
                "docling_label": old_label,
                # Best-effort matcher: same label + a text-prefix anchor.
                # Reviewer can refine the rule later via the management UI.
                "text_starts_with": text[:40] if text else None,
            },
            action={"set_label": new_label.value},
            description=rule_description or (
                f"Reviewer override on doc {document_id} p{page_no}: "
                f"{old_label} → {new_label.value}"
            ),
            is_active=True,
        )
        session.add(rule)
        await session.flush()
        rule_id = str(rule.id)

    # Append override record on the page.
    page = await session.scalar(
        select(ParsePageORM).where(
            ParsePageORM.document_id == document_id,
            ParsePageORM.page_number == page_no,
        )
    )
    if page is None:
        raise OverrideError(f"parse_pages row not found for page {page_no}")

    record = make_override_record(
        element_index=element_index,
        self_ref=item.get("self_ref"),
        override_type=OverrideType.TYPE_CHANGE,
        old_value=old_label,
        new_value=new_label.value,
        reason=reason,
        rule_id=rule_id,
    )
    # SQLAlchemy doesn't detect JSONB mutation of nested lists; assign new list.
    page.element_overrides = [*page.element_overrides, record]
    await session.flush()

    logger.info(
        "override_element_type: doc=%s page=%d idx=%d %s→%s rule=%s",
        document_id, page_no, element_index, old_label, new_label.value, rule_id,
    )
    return {
        "old_label": old_label,
        "new_label": new_label.value,
        "rule_id": rule_id,
        "self_ref": item.get("self_ref"),
    }


async def toggle_element_inclusion(
    session: AsyncSession,
    *,
    document_id: UUID,
    page_no: int,
    element_index: int,
    include_in_chunks: bool,
    reason: str = "",
) -> dict:
    """Force-include or force-exclude an element from chunks.

    Mutates parsed.json by setting a `reviewer_include_in_chunks` flag on
    the element. The chunker reads this flag and bypasses the default
    `is_informational(content_role)` filter for the affected items.
    """
    parsed = _load_parsed(document_id)
    item = _find_element(parsed, page_no, element_index)

    old_default = item.get("reviewer_include_in_chunks")
    item["reviewer_include_in_chunks"] = include_in_chunks
    item["reviewer_override"] = True
    item["reviewer_override_at"] = datetime.now(timezone.utc).isoformat()

    _save_parsed(document_id, parsed)

    page = await session.scalar(
        select(ParsePageORM).where(
            ParsePageORM.document_id == document_id,
            ParsePageORM.page_number == page_no,
        )
    )
    if page is None:
        raise OverrideError(f"parse_pages row not found for page {page_no}")

    record = make_override_record(
        element_index=element_index,
        self_ref=item.get("self_ref"),
        override_type=OverrideType.INCLUSION_TOGGLE,
        old_value=str(old_default) if old_default is not None else None,
        new_value=str(include_in_chunks),
        include_in_chunks=include_in_chunks,
        reason=reason,
    )
    page.element_overrides = [*page.element_overrides, record]
    await session.flush()

    logger.info(
        "toggle_element_inclusion: doc=%s page=%d idx=%d include=%s",
        document_id, page_no, element_index, include_in_chunks,
    )
    return {
        "self_ref": item.get("self_ref"),
        "include_in_chunks": include_in_chunks,
    }


__all__ = [
    "OverrideError",
    "override_element_type",
    "toggle_element_inclusion",
]
