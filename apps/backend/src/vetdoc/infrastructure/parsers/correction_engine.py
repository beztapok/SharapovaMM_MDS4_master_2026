"""Apply user-defined correction rules to parsed elements.

Pipeline order in workers/parsing_tasks.py::parse_pdf:
  Docling parse
    → page_renderer (PNGs)
    → correction_engine.apply_rules(...)         ← THIS module
    → content_classifier (assigns content_role)
    → per-page QA + parse_pages insert

We run BEFORE the classifier so that when a rule changes a `picture` to
`document_index`, the classifier sees the corrected label and assigns
the right content_role downstream.

Rules are loaded with `WHERE is_active = TRUE` (indexed in 0004 migration);
a per-rule counter `times_applied` is incremented on each match so the
management UI can surface "this rule fired 47×".
"""

from __future__ import annotations

import logging
from typing import Iterable

from sqlalchemy.orm import Session

from vetdoc.domain.correction_rule import (
    MatchContext,
    apply_action,
    evaluate_condition,
)
from vetdoc.infrastructure.db.models import CorrectionRuleORM

logger = logging.getLogger(__name__)


def load_active_rules(session: Session) -> list[CorrectionRuleORM]:
    """Return rules with is_active=TRUE, oldest first (FIFO precedence)."""
    return list(
        session.scalars(
            CorrectionRuleORM.__table__.select()
            .where(CorrectionRuleORM.is_active.is_(True))
            .order_by(CorrectionRuleORM.created_at.asc())
        ).mappings().all()  # rows as RowMapping for stable read access
    )


def _load_rules_orm(session: Session) -> list[CorrectionRuleORM]:
    """Same as load_active_rules but returns ORM objects (so we can ++ counter)."""
    from sqlalchemy import select as _sel
    return list(
        session.scalars(
            _sel(CorrectionRuleORM)
            .where(CorrectionRuleORM.is_active.is_(True))
            .order_by(CorrectionRuleORM.created_at.asc())
        ).all()
    )


def apply_rules_to_page(
    items: Iterable[dict],
    *,
    page_no: int,
    total_pages: int,
    rules: list[CorrectionRuleORM],
) -> int:
    """Mutate each item if any active rule matches. Returns total mutations.

    First-match-wins: once a rule mutates an item, no later rule is tried
    on the same item. This keeps the rule set predictable — reviewer reorders
    rules by created_at if they need different precedence.
    """
    mutations = 0
    ctx = MatchContext(page_no=page_no, total_pages=total_pages)
    for item in items:
        for rule in rules:
            try:
                matched = evaluate_condition(rule.condition, item, ctx)
            except (ValueError, TypeError) as exc:
                # Bad rule shape in DB — log and skip; don't crash the parse.
                logger.warning(
                    "correction_rule %s has invalid condition: %s", rule.id, exc,
                )
                continue
            if not matched:
                continue
            try:
                changed = apply_action(rule.action, item)
            except (ValueError, TypeError) as exc:
                logger.warning(
                    "correction_rule %s has invalid action: %s", rule.id, exc,
                )
                continue
            if changed:
                mutations += 1
                rule.times_applied += 1
                item.setdefault("rule_applied", []).append(str(rule.id))
            break  # first match wins
    return mutations


def apply_rules_to_document(
    raw_json: dict,
    session: Session,
) -> dict[str, int]:
    """Walk every text/table/picture in parsed.json, apply active rules.

    Returns {"rules_applied": N, "items_mutated": M, "total_pages": P}.
    Mutates raw_json in place; the caller writes it back to disk.
    """
    rules = _load_rules_orm(session)
    if not rules:
        return {"rules_applied": 0, "items_mutated": 0, "total_pages": 0}

    pages = raw_json.get("pages") or {}
    total_pages = len(pages)
    items_mutated = 0

    for kind in ("texts", "tables", "pictures"):
        for item in raw_json.get(kind) or []:
            page_no = ((item.get("prov") or [{}])[0]).get("page_no") or 1
            items_mutated += apply_rules_to_page(
                [item], page_no=page_no, total_pages=total_pages, rules=rules,
            )

    # The session is the worker's sync session — caller commits.
    logger.info(
        "correction_engine: %d rules active, %d items mutated across %d pages",
        len(rules), items_mutated, total_pages,
    )
    return {
        "rules_applied": len(rules),
        "items_mutated": items_mutated,
        "total_pages": total_pages,
    }


__all__ = [
    "apply_rules_to_document",
    "apply_rules_to_page",
    "load_active_rules",
]
