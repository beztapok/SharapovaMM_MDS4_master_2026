"""Phase 4 Sprint 3 — retriever build_where_filter extension tests.

Verifies that the Chroma ``where`` clause excludes deprecated chunks by
default (per spec §FR-7 / INV-3). An opt-in flag re-includes them — used
by future historical query intents (Phase 4.5) but disabled in
production.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-7.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 3 step 8.
"""

from __future__ import annotations

from vetdoc_agent.core.retriever import build_where_filter


def _flatten_and(where: dict) -> dict:
    """Helper: collapse Chroma ``$and`` wrapper back to a flat dict so tests
    can assert about logical content regardless of dialect packaging."""
    if "$and" in where:
        flat = {}
        for clause in where["$and"]:
            flat.update(clause)
        return flat
    return where


def test_default_filter_excludes_deprecated_chunks():
    where = build_where_filter()
    flat = _flatten_and(where)
    # is_deprecated must be present and explicitly compare to True (not).
    # Chroma's filter doesn't accept `$eq: None` reliably across versions,
    # so we use a bool sentinel: chunks have is_deprecated=False (or absent)
    # by default and only ARCHIVED chunks get is_deprecated=True.
    assert "is_deprecated" in flat
    assert flat["is_deprecated"] == {"$ne": True}


def test_default_filter_keeps_validation_status_approved():
    """INV-3: refusal precondition must remain in place."""
    where = build_where_filter()
    flat = _flatten_and(where)
    assert flat["validation_status"] == {"$eq": "approved"}


def test_default_filter_uses_chroma_and_operator_for_multi_clause():
    """Chroma rejects flat multi-key where; multi-clause must use $and."""
    where = build_where_filter()
    assert "$and" in where
    assert isinstance(where["$and"], list)
    assert len(where["$and"]) == 2


def test_include_deprecated_flag_removes_deprecated_clause():
    """Phase 4.5 historical query path: agent opt-in to retrieve archived
    chunks for "how did we treat X 10 years ago?" intent.

    When only one clause remains, we drop $and and use the simpler flat
    form (Chroma's documented happy-path)."""
    where = build_where_filter(include_deprecated=True)
    assert "is_deprecated" not in str(where)
    # validation_status filter still applies — never retrieve unvalidated.
    assert where == {"validation_status": {"$eq": "approved"}}


def test_species_kwarg_still_accepted_for_api_symmetry():
    """species filter stays Python-side post-filter (existing Phase 1 quirk);
    this test just guarantees the kwarg doesn't crash the call."""
    where = build_where_filter(species="cat")
    flat = _flatten_and(where)
    assert flat["validation_status"] == {"$eq": "approved"}


def test_both_kwargs_combinable():
    where = build_where_filter(species="cat", include_deprecated=True)
    assert "is_deprecated" not in str(where)
