"""Phase 3 Sprint 0 — corpus lifecycle hook schema tests.

Migration ``0009_corpus_lifecycle_hooks`` adds three nullable columns to
``documents`` (``published_year``, ``edition``, ``authority_level``).
These tests verify:

  1. Domain entity ``Document`` accepts the new fields and defaults to
     ``None``.
  2. ORM ``DocumentORM`` has the matching columns with correct types.
  3. Pydantic DTOs (``DocumentRead`` + ``DocumentLifecycleUpdate``)
     surface them and reject extra fields (forbid extra on PATCH).
  4. Migration file exists with proper revision linkage.

End-to-end behavior (upload form accepts fields, PATCH endpoint persists
them) is covered by the existing API smoke flow — Phase 1 baseline
tests stay green because all new fields are nullable / opt-in.

Spec ref: ``specs/phase-3-graphrag-ragas/spec.md §FR-8``.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

import pytest

from vetdoc.domain.document import Document, DocumentLanguage, ProcessingStatus
from vetdoc.infrastructure.db.models import DocumentORM
from vetdoc.schemas.document import DocumentLifecycleUpdate, DocumentRead


# ── Domain entity ────────────────────────────────────────────────────────────


def test_document_entity_defaults_lifecycle_fields_to_none():
    doc = Document(
        id=uuid4(),
        title="Test",
        filename="test.pdf",
        original_path="/tmp/test.pdf",
        processed_path=None,
        language=DocumentLanguage.EN,
        status=ProcessingStatus.PENDING,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    assert doc.published_year is None
    assert doc.edition is None
    assert doc.authority_level is None


def test_document_entity_accepts_lifecycle_fields():
    doc = Document(
        id=uuid4(),
        title="BSAVA Manual",
        filename="bsava.pdf",
        original_path="/tmp/bsava.pdf",
        processed_path=None,
        language=DocumentLanguage.EN,
        status=ProcessingStatus.PUSHED,
        created_at=datetime.now(),
        updated_at=datetime.now(),
        published_year=2018,
        edition="8th ed.",
        authority_level="peer_reviewed",
    )
    assert doc.published_year == 2018
    assert doc.edition == "8th ed."
    assert doc.authority_level == "peer_reviewed"


# ── ORM ──────────────────────────────────────────────────────────────────────


def test_documentorm_has_lifecycle_columns():
    table = DocumentORM.__table__
    assert "published_year" in table.columns
    assert "edition" in table.columns
    assert "authority_level" in table.columns

    # All three must be nullable — Phase 1/2 don't depend on them.
    assert table.columns["published_year"].nullable is True
    assert table.columns["edition"].nullable is True
    assert table.columns["authority_level"].nullable is True

    # Edition / authority_level are short strings — sanity bounds.
    assert table.columns["edition"].type.length == 64
    assert table.columns["authority_level"].type.length == 32


# ── DTOs ─────────────────────────────────────────────────────────────────────


def test_document_read_dto_carries_lifecycle_fields():
    dto = DocumentRead(
        id=uuid4(),
        title="x",
        filename="x.pdf",
        language="en",
        status="pushed",
        error=None,
        created_at=datetime.now(),
        updated_at=datetime.now(),
        published_year=2024,
        edition="9th ed.",
        authority_level="textbook",
    )
    assert dto.published_year == 2024
    assert dto.edition == "9th ed."
    assert dto.authority_level == "textbook"


def test_document_lifecycle_update_accepts_partial_payload():
    """PATCH semantics: only fields present in JSON are touched."""
    payload = DocumentLifecycleUpdate(published_year=2020)
    assert payload.model_dump(exclude_unset=True) == {"published_year": 2020}
    # unset edition/authority_level NOT serialized
    assert "edition" not in payload.model_dump(exclude_unset=True)


def test_document_lifecycle_update_accepts_explicit_null_to_clear():
    """Explicit null clears a column; differentiated from omission."""
    payload = DocumentLifecycleUpdate(edition=None)
    dumped = payload.model_dump(exclude_unset=True)
    assert dumped == {"edition": None}


def test_document_lifecycle_update_rejects_extra_fields():
    """Forbid unknown fields — prevent typo-spam by API clients."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        DocumentLifecycleUpdate(notes="not a real field")  # type: ignore[call-arg]


def test_document_lifecycle_update_accepts_all_fields():
    payload = DocumentLifecycleUpdate(
        published_year=2018,
        edition="8th",
        authority_level="peer_reviewed",
    )
    assert payload.published_year == 2018
    assert payload.edition == "8th"
    assert payload.authority_level == "peer_reviewed"


# ── Migration metadata ──────────────────────────────────────────────────────


def _load_migration_module(name: str):
    """Load alembic migration file by filename (alembic/versions/ isn't a package)."""
    import importlib.util
    from pathlib import Path

    # tests/unit/test_*.py → tests/unit → tests → backend root
    backend_root = Path(__file__).resolve().parents[2]
    path = backend_root / "alembic" / "versions" / f"{name}.py"
    assert path.exists(), f"migration file missing: {path}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def test_migration_0009_revision_chain():
    """Migration must chain from 0008 (latest pre-Phase-3) head."""
    mig = _load_migration_module("0009_corpus_lifecycle_hooks")
    assert mig.revision == "0009_corpus_lifecycle_hooks"
    assert mig.down_revision == "0008_geo_dist_content_types"


def test_migration_0009_upgrade_and_downgrade_callable():
    """Functions importable + callable signature is right (no smoke run)."""
    mig = _load_migration_module("0009_corpus_lifecycle_hooks")
    assert callable(mig.upgrade)
    assert callable(mig.downgrade)
