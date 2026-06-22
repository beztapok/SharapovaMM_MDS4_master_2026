"""Closed schema for correction rule conditions and actions.

Used by:
  - api/correction_rules.py — Pydantic validation at the boundary
  - infrastructure/parsers/correction_engine.py — matcher / action applier
  - application/override_element.py — auto-create rule from a manual override

The shape is INTENTIONALLY narrow. We accept only matchers/actions that
the engine can execute deterministically — no arbitrary code, no regex
flags beyond IGNORECASE, no nested boolean trees. This keeps the rules
auditable and the engine fast.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from vetdoc.domain.element_override import DoclingLabel


# ─── Condition (matcher) ─────────────────────────────────────────────────

class RuleCondition(BaseModel):
    """A matcher tested against a single classified element on a page.

    All fields optional and ANDed: a rule with `docling_label="picture"` and
    `text_starts_with="Таблиця"` matches only items where BOTH hold.
    Empty condition matches every element (caller should reject empty rules).
    """

    docling_label: DoclingLabel | None = None
    text_starts_with: str | None = Field(
        default=None,
        description="Anchored prefix match (case-sensitive). Trims item text first.",
    )
    text_matches: str | None = Field(
        default=None,
        description="Python regex tested with re.search and re.IGNORECASE.",
    )
    page_position: Literal["first_page", "first_5_pages", "last_page"] | None = None

    @field_validator("text_matches")
    @classmethod
    def _validate_regex(cls, v: str | None) -> str | None:
        if v is None:
            return v
        try:
            re.compile(v, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"invalid regex: {exc}") from exc
        return v

    def is_empty(self) -> bool:
        return all(
            getattr(self, f) is None
            for f in ("docling_label", "text_starts_with", "text_matches", "page_position")
        )


# ─── Action ──────────────────────────────────────────────────────────────

class RuleAction(BaseModel):
    """What to do when a condition matches. At least one field must be set.

    Field semantics mirror the manual override endpoints:
      set_label                → equivalent to PATCH /elements/{i}/type
      set_include_in_chunks    → equivalent to PATCH /elements/{i}/inclusion
      set_content_role         → bypass classifier and pin a role
    """

    set_label: DoclingLabel | None = None
    set_include_in_chunks: bool | None = None
    set_content_role: str | None = None

    def is_empty(self) -> bool:
        return all(
            getattr(self, f) is None
            for f in ("set_label", "set_include_in_chunks", "set_content_role")
        )


# ─── Match context (passed to the engine per element) ────────────────────

class MatchContext(BaseModel):
    """Per-element ambient info the engine uses to evaluate page_position."""

    page_no: int
    total_pages: int


def evaluate_condition(
    condition: dict[str, Any] | RuleCondition,
    item: dict[str, Any],
    ctx: MatchContext,
) -> bool:
    """True iff `condition` matches `item` in `ctx`. Tolerates dict input
    (rules come from JSONB) by parsing through Pydantic — invalid stored
    rules raise ValueError so the engine can log + skip them."""
    cond = condition if isinstance(condition, RuleCondition) else RuleCondition(**condition)

    if cond.is_empty():
        return False  # never match; refuse to globally relabel everything

    if cond.docling_label is not None:
        if (item.get("label") or "").lower() != cond.docling_label.value:
            return False

    text = (item.get("text") or "").strip()
    if cond.text_starts_with is not None:
        if not text.startswith(cond.text_starts_with):
            return False

    if cond.text_matches is not None:
        if not re.search(cond.text_matches, text, re.IGNORECASE):
            return False

    if cond.page_position is not None:
        if cond.page_position == "first_page" and ctx.page_no != 1:
            return False
        if cond.page_position == "first_5_pages" and ctx.page_no > 5:
            return False
        if cond.page_position == "last_page" and ctx.page_no != ctx.total_pages:
            return False

    return True


def apply_action(action: dict[str, Any] | RuleAction, item: dict[str, Any]) -> bool:
    """Mutate `item` per `action`. Returns True if anything actually changed."""
    act = action if isinstance(action, RuleAction) else RuleAction(**action)
    if act.is_empty():
        return False

    changed = False
    if act.set_label is not None and item.get("label") != act.set_label.value:
        item["label"] = act.set_label.value
        changed = True
    if act.set_include_in_chunks is not None:
        if item.get("reviewer_include_in_chunks") != act.set_include_in_chunks:
            item["reviewer_include_in_chunks"] = act.set_include_in_chunks
            changed = True
    if act.set_content_role is not None and item.get("content_role") != act.set_content_role:
        item["content_role"] = act.set_content_role
        item["content_role_reason"] = (
            (item.get("content_role_reason") or "")
            + " | rule-applied"
        ).strip(" |")
        changed = True
    return changed


__all__ = [
    "MatchContext",
    "RuleAction",
    "RuleCondition",
    "apply_action",
    "evaluate_condition",
]
