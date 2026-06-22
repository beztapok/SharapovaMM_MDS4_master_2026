"""Element override types and the closed set of Docling labels we accept.

Used by:
  - application/override_element.py — mutates parsed.json + persists record
  - application/inclusion_toggle.py — sets include_in_chunks flag
  - infrastructure/parsers/correction_engine.py — same action shape

`DOCLING_LABELS` is the subset of Docling DocItemLabel values we surface to
reviewers. The full Docling set has more (FORMULA, CODE, FORM, KEY_VALUE_REGION)
but those don't appear in veterinary PDFs, so we keep the dropdown short.
"""

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any


class DoclingLabel(StrEnum):
    """Subset of `docling_core.types.doc.labels.DocItemLabel` we accept.

    Kept as a closed enum at the API boundary so the reviewer can only pick
    something the chunker / classifier downstream knows how to handle.
    """
    # Body content
    PARAGRAPH = "paragraph"
    TEXT = "text"
    SECTION_HEADER = "section_header"
    TITLE = "title"
    LIST = "list"
    LIST_ITEM = "list_item"
    CAPTION = "caption"
    FOOTNOTE = "footnote"
    TABLE = "table"
    PICTURE = "picture"
    CHART = "chart"
    # Meta / navigation
    PAGE_HEADER = "page_header"
    PAGE_FOOTER = "page_footer"
    DOCUMENT_INDEX = "document_index"
    REFERENCE = "reference"


class OverrideType(StrEnum):
    TYPE_CHANGE = "type_change"
    INCLUSION_TOGGLE = "inclusion_toggle"
    REPARSE = "reparse"
    # Pending annotation: reviewer says "this region is a TABLE" but doesn't
    # process it immediately. Multiple hints accumulate per page; the
    # reviewer triggers a batch apply via POST /pages/{n}/apply-hints.
    REGION_HINT = "region_hint"


def make_override_record(
    *,
    element_index: int,
    self_ref: str | None,
    override_type: OverrideType,
    old_value: str | None = None,
    new_value: str | None = None,
    include_in_chunks: bool | None = None,
    reason: str = "",
    rule_id: str | None = None,
    reparse_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a single record for `parse_pages.element_overrides`.

    `self_ref` (e.g. `"#/pictures/4"`) is stored alongside `element_index`
    because element_index is fragile across re-parses — if Docling reorders
    items, the index shifts but self_ref stays stable for that item identity.
    """
    record: dict[str, Any] = {
        "element_index": element_index,
        "self_ref": self_ref,
        "override_type": override_type.value,
        "old_value": old_value,
        "new_value": new_value,
        "reason": reason,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if include_in_chunks is not None:
        record["include_in_chunks"] = include_in_chunks
    if rule_id is not None:
        record["rule_id"] = rule_id
    if reparse_result is not None:
        record["reparse_result"] = reparse_result
    return record


def find_override(
    overrides: list[dict[str, Any]],
    *,
    element_index: int,
    override_type: OverrideType,
) -> dict[str, Any] | None:
    """Return the most-recent override for an (element_index, type) pair,
    or None. The list is append-only — last entry wins."""
    matching = [
        o for o in overrides
        if o.get("element_index") == element_index
        and o.get("override_type") == override_type.value
    ]
    return matching[-1] if matching else None


def make_region_hint_record(
    *,
    hint_id: str,
    bbox: dict[str, float],
    expected_type: str,
    processing_mode: str,
    description: str = "",
) -> dict[str, Any]:
    """Build a queued region-hint record stored on parse_pages.element_overrides.

    Hints are processed in a batch via the apply-hints endpoint — until then
    they stay `applied=False` so the reviewer can edit/remove them.
    """
    from datetime import datetime, timezone
    return {
        "hint_id": hint_id,
        "override_type": OverrideType.REGION_HINT.value,
        "bbox": bbox,
        "expected_type": expected_type,
        "processing_mode": processing_mode,
        "description": description,
        "applied": False,
        "applied_at": None,
        "result_self_ref": None,
        "suppressed_count": None,
        "error": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def region_hints(overrides: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """All region_hint records, oldest first."""
    return [
        o for o in overrides
        if o.get("override_type") == OverrideType.REGION_HINT.value
    ]


def pending_region_hints(overrides: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Region hints that have not yet been applied."""
    return [h for h in region_hints(overrides) if not h.get("applied")]


__all__ = [
    "DoclingLabel",
    "OverrideType",
    "find_override",
    "make_override_record",
    "make_region_hint_record",
    "pending_region_hints",
    "region_hints",
]
