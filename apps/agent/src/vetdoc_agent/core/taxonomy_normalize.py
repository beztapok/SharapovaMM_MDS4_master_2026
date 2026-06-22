"""Phase 4 Sprint 5 — overlay-aware normalize_* wrappers.

The static ``normalize_drug`` / ``normalize_condition`` in
``vetdoc.domain.taxonomy`` remain pure (input → static-dict lookup →
passthrough). This module adds the dynamic-overlay layer on top, used by
batch jobs:

* ``application/build_graph.py`` — when constructing graph nodes.
* ``application/auto_tag_relations.py`` — after LLM extraction.

Precedence (curator > seed > passthrough):
  1. Overlay (DB ``taxonomy_aliases_dynamic`` — runtime curator decisions)
  2. Static (``DRUG_ALIASES`` / ``CONDITION_ALIASES`` — thesis-time seed)
  3. Passthrough (lowercased + trimmed raw value)

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
"""

from __future__ import annotations

from sqlalchemy import Engine

from vetdoc.domain.taxonomy import normalize_condition, normalize_drug
from vetdoc_agent.infrastructure.taxonomy_alias_repo import get_overlay_dict


def normalize_drug_dyn(engine: Engine, raw: str | None) -> str | None:
    """Overlay-first normalize_drug. Same passthrough semantics for unknown."""
    if not raw:
        return raw
    key = raw.lower().strip()
    overlay = get_overlay_dict(engine, "drug")
    if key in overlay:
        return overlay[key]
    return normalize_drug(raw)


def normalize_condition_dyn(engine: Engine, raw: str | None) -> str | None:
    """Overlay-first normalize_condition."""
    if not raw:
        return raw
    key = raw.lower().strip()
    overlay = get_overlay_dict(engine, "condition")
    if key in overlay:
        return overlay[key]
    return normalize_condition(raw)
