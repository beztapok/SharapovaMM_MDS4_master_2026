"""Regression for Phase 5 Sprint 4.6 / AC-11 (plan.md §11 D-13).

Every role the LLM curator can emit (closed set in
``ALLOWED_ROLES``) must be classifiable by the chunker's
``is_informational()`` predicate. Before Sprint 4.6 ``section_header``
and ``caption`` were emitted but unknown → ``is_informational`` returned
False → chunker silently filtered → ESCCAP GL3 page 5 lost the
"EXTERNAL PARASITES OF DOGS AND CATS" heading + Table 1 caption.

This test fails when a new role is added to ``ALLOWED_ROLES`` without
a deliberate classification decision.
"""

from __future__ import annotations

import pytest

from vetdoc.domain.content_role import (
    ContentRole,
    informational_roles,
    is_informational,
    meta_roles,
)
from vetdoc.infrastructure.llm.verdict_schemas import ALLOWED_ROLES


# Explicit classification of each LLM-emittable role. The point of the
# manifest is that adding a new role to ALLOWED_ROLES forces the dev to
# pick a side here — silent inclusion or silent exclusion is what got us
# into Sprint 4.6.
_EXPECTED_CLASSIFICATION: dict[str, bool] = {
    # informational — content reaches knowledge base
    "body_text": True,
    "section_header": True,   # D-13 fix: chunker uses as heading_path
    "caption": True,          # D-13 fix: caption attaches to table/picture
    # META — kept on disk for review, never chunked
    "footnote": False,        # unfolded into table cells, not standalone
    "references": False,
    "toc": False,
    "header_footer": False,
    "legal": False,
    "author_info": False,
}


def test_every_llm_emittable_role_is_in_ContentRole_enum():
    """Each label in ALLOWED_ROLES must be a real ContentRole member.

    Without this, an LLM verdict like ``role="section_header"`` lands as
    a bare string in ``parsed.json`` that the chunker can't reason
    about. D-13 root cause.
    """
    enum_values = {r.value for r in ContentRole}
    for role in ALLOWED_ROLES:
        assert role in enum_values, (
            f"LLM emits role={role!r} but it's not in ContentRole enum. "
            f"Add it to apps/backend/src/vetdoc/domain/content_role.py "
            f"and mark it in _INFORMATIONAL or accept META filtering."
        )


def test_every_llm_emittable_role_has_explicit_classification():
    """Manifest above must cover every role in ALLOWED_ROLES — no
    silent additions."""
    manifest_keys = set(_EXPECTED_CLASSIFICATION)
    assert manifest_keys == set(ALLOWED_ROLES), (
        f"Manifest mismatch. Add to _EXPECTED_CLASSIFICATION: "
        f"{set(ALLOWED_ROLES) - manifest_keys}, remove stale: "
        f"{manifest_keys - set(ALLOWED_ROLES)}"
    )


@pytest.mark.parametrize("role,expected_informational", list(_EXPECTED_CLASSIFICATION.items()))
def test_is_informational_matches_manifest(role: str, expected_informational: bool):
    """``is_informational()`` must agree with the explicit manifest.

    If this test fails for ``section_header`` or ``caption`` returning
    False, the D-13 fix hasn't been applied yet — see content_role.py
    ``_INFORMATIONAL`` set.
    """
    assert is_informational(role) is expected_informational, (
        f"Role {role!r}: manifest says informational={expected_informational}, "
        f"but is_informational() returned {is_informational(role)}. "
        f"Either fix _INFORMATIONAL set in content_role.py or update the "
        f"manifest above (and document why)."
    )


def test_section_header_is_informational_explicit_check():
    """D-13 narrowest possible smoke. ESCCAP GL3 evidence: page 5
    heading "EXTERNAL PARASITES OF DOGS AND CATS" → LLM
    section_header conf=0.99 → after auto-flip role='section_header'
    → must be informational, else chunker drops it."""
    assert is_informational("section_header") is True


def test_caption_is_informational_explicit_check():
    """D-13 narrowest possible smoke. ESCCAP GL3 evidence: page 5
    "Table 1: External parasites…" → LLM caption conf=1.0 → after
    auto-flip role='caption' → must be informational."""
    assert is_informational("caption") is True


def test_meta_set_does_not_leak_informational():
    """Sanity check: a META role from the manifest must NOT appear in
    the informational set."""
    info = informational_roles()
    for role, is_info in _EXPECTED_CLASSIFICATION.items():
        if not is_info:
            assert role not in {r.value for r in info}, (
                f"META role {role!r} leaked into informational set."
            )


def test_meta_helper_includes_footnote_and_header_footer():
    """``meta_roles()`` returns the complement of informational. Spot
    check that obvious META roles are surfaced — guards against the
    inverse of the Sprint 4.6 bug (accidentally turning everything
    informational)."""
    meta = {r.value for r in meta_roles()}
    assert "footnote" in meta
    assert "header_footer" in meta
    assert "toc" in meta
    assert "references" in meta
