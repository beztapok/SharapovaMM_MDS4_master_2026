"""Phase 4 Sprint 0 — DocumentLifecycleUpdate v2 + DocumentRead DTO tests.

Verifies that the PATCH /lifecycle payload + read DTO carry the two new
Phase 4 fields (`supersedes_doc_id`, `publisher`) AND enforce the closed
4-level enum on `authority_level` at Pydantic boundary so the client sees
422 instead of a downstream 500 from the DB CHECK constraint.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-1, AC-1.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §3.1, §8 Sprint 0 step 5-6.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from vetdoc.schemas.document import DocumentLifecycleUpdate, DocumentRead


# ── DocumentRead exposure ───────────────────────────────────────────────────


def test_document_read_carries_supersedes_doc_id_and_publisher():
    older = uuid4()
    dto = DocumentRead(
        id=uuid4(),
        title="BSAVA 9th ed.",
        filename="bsava-9.pdf",
        language="en",
        status="pushed",
        error=None,
        created_at=datetime.now(),
        updated_at=datetime.now(),
        published_year=2024,
        edition="9th ed.",
        authority_level="textbook",
        supersedes_doc_id=older,
        publisher="BSAVA",
    )
    assert dto.supersedes_doc_id == older
    assert dto.publisher == "BSAVA"


def test_document_read_defaults_new_fields_to_none():
    dto = DocumentRead(
        id=uuid4(),
        title="x",
        filename="x.pdf",
        language="en",
        status="pushed",
        error=None,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    assert dto.supersedes_doc_id is None
    assert dto.publisher is None


# ── DocumentLifecycleUpdate: supersedes_doc_id ──────────────────────────────


def test_lifecycle_update_accepts_supersedes_doc_id_as_uuid():
    older = uuid4()
    payload = DocumentLifecycleUpdate(supersedes_doc_id=older)
    assert payload.supersedes_doc_id == older
    assert payload.model_dump(exclude_unset=True) == {"supersedes_doc_id": older}


def test_lifecycle_update_accepts_supersedes_doc_id_as_string_coerced():
    older = uuid4()
    payload = DocumentLifecycleUpdate.model_validate(
        {"supersedes_doc_id": str(older)}
    )
    assert payload.supersedes_doc_id == older
    assert isinstance(payload.supersedes_doc_id, UUID)


def test_lifecycle_update_rejects_invalid_uuid_for_supersedes_doc_id():
    with pytest.raises(ValidationError):
        DocumentLifecycleUpdate.model_validate({"supersedes_doc_id": "not-a-uuid"})


def test_lifecycle_update_accepts_explicit_null_supersedes_to_clear():
    payload = DocumentLifecycleUpdate(supersedes_doc_id=None)
    assert payload.model_dump(exclude_unset=True) == {"supersedes_doc_id": None}


# ── DocumentLifecycleUpdate: publisher ──────────────────────────────────────


def test_lifecycle_update_accepts_publisher_string():
    payload = DocumentLifecycleUpdate(publisher="ESCCAP")
    assert payload.publisher == "ESCCAP"
    assert payload.model_dump(exclude_unset=True) == {"publisher": "ESCCAP"}


def test_lifecycle_update_rejects_publisher_longer_than_128_chars():
    """Pydantic boundary mirrors DB column width — fail fast, not 500."""
    with pytest.raises(ValidationError):
        DocumentLifecycleUpdate(publisher="x" * 129)


def test_lifecycle_update_accepts_publisher_at_128_char_boundary():
    payload = DocumentLifecycleUpdate(publisher="x" * 128)
    assert payload.publisher == "x" * 128


def test_lifecycle_update_accepts_explicit_null_publisher_to_clear():
    payload = DocumentLifecycleUpdate(publisher=None)
    assert payload.model_dump(exclude_unset=True) == {"publisher": None}


# ── DocumentLifecycleUpdate: authority_level closed-set guard ───────────────


@pytest.mark.parametrize(
    "valid_value",
    ["peer_reviewed", "guideline", "textbook", "clinic_internal"],
)
def test_lifecycle_update_accepts_each_authority_level(valid_value):
    payload = DocumentLifecycleUpdate(authority_level=valid_value)
    assert payload.authority_level == valid_value


def test_lifecycle_update_rejects_unknown_authority_level():
    """Pydantic boundary returns 422; without it the DB CHECK gives 500."""
    with pytest.raises(ValidationError):
        DocumentLifecycleUpdate(authority_level="bogus")


def test_lifecycle_update_accepts_explicit_null_authority_to_clear():
    payload = DocumentLifecycleUpdate(authority_level=None)
    assert payload.model_dump(exclude_unset=True) == {"authority_level": None}


# ── Combined / forbid-extra ─────────────────────────────────────────────────


def test_lifecycle_update_accepts_all_phase4_fields_together():
    older = uuid4()
    payload = DocumentLifecycleUpdate(
        published_year=2024,
        edition="9th ed.",
        authority_level="textbook",
        supersedes_doc_id=older,
        publisher="BSAVA",
    )
    assert payload.published_year == 2024
    assert payload.edition == "9th ed."
    assert payload.authority_level == "textbook"
    assert payload.supersedes_doc_id == older
    assert payload.publisher == "BSAVA"


def test_lifecycle_update_still_rejects_extra_fields():
    """Phase 3 forbid-extra contract preserved."""
    with pytest.raises(ValidationError):
        DocumentLifecycleUpdate.model_validate({"foo": "bar"})


def test_lifecycle_update_accepts_published_month_1_to_12():
    """Alembic 0013 refinement — every valid month 1..12 round-trips."""
    for m in range(1, 13):
        payload = DocumentLifecycleUpdate(published_month=m)
        assert payload.published_month == m


def test_lifecycle_update_rejects_published_month_out_of_range():
    """Pydantic ge=1, le=12 returns 422 before reaching DB CHECK."""
    with pytest.raises(ValidationError):
        DocumentLifecycleUpdate(published_month=0)
    with pytest.raises(ValidationError):
        DocumentLifecycleUpdate(published_month=13)


def test_lifecycle_update_accepts_explicit_null_month_to_clear():
    """PATCH semantics — explicit null clears the column."""
    payload = DocumentLifecycleUpdate(published_month=None)
    data = payload.model_dump(exclude_unset=True)
    assert "published_month" in data
    assert data["published_month"] is None


def test_lifecycle_update_partial_payload_only_serializes_set_fields():
    payload = DocumentLifecycleUpdate(publisher="ESCCAP")
    dumped = payload.model_dump(exclude_unset=True)
    assert dumped == {"publisher": "ESCCAP"}
    assert "supersedes_doc_id" not in dumped
    assert "published_year" not in dumped
