"""Phase 4 Sprint 2 — conflict_reviews schema tests.

Verifies migration 0011 + ConflictReviewORM. The table holds one row
per detected conflict pair; UNIQUE composite prevents duplicate rows
on idempotent re-runs of the detector.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §4.2, §4.4.
"""

from __future__ import annotations

from pathlib import Path

from vetdoc.infrastructure.db.models import ConflictReviewORM


# ── ORM schema ─────────────────────────────────────────────────────────────


def test_conflict_review_orm_has_all_required_columns():
    cols = ConflictReviewORM.__table__.columns
    expected = {
        "id", "type", "severity",
        "entity_label", "entity_key", "relation_type",
        "target_label", "target_key",
        "existing_doc_id", "existing_chunk_id", "existing_props",
        "incoming_doc_id", "incoming_chunk_id", "incoming_props",
        "status", "resolution", "resolved_by", "resolved_at", "note",
        "created_at",
    }
    actual = set(cols.keys())
    assert expected <= actual, f"missing columns: {expected - actual}"


def test_conflict_review_required_columns_not_nullable():
    cols = ConflictReviewORM.__table__.columns
    for required in [
        "type", "severity", "entity_label", "entity_key", "relation_type",
        "existing_doc_id", "existing_chunk_id", "existing_props",
        "incoming_doc_id", "incoming_chunk_id", "incoming_props",
        "status",
    ]:
        assert cols[required].nullable is False, f"{required} should be NOT NULL"


def test_conflict_review_optional_columns_nullable():
    cols = ConflictReviewORM.__table__.columns
    for opt in [
        "target_label", "target_key", "resolution",
        "resolved_by", "resolved_at", "note",
    ]:
        assert cols[opt].nullable is True, f"{opt} should be nullable"


def test_conflict_review_string_widths_match_spec():
    cols = ConflictReviewORM.__table__.columns
    assert cols["type"].type.length == 32
    assert cols["severity"].type.length == 16
    assert cols["entity_label"].type.length == 32
    assert cols["entity_key"].type.length == 256
    assert cols["relation_type"].type.length == 64
    assert cols["target_label"].type.length == 32
    assert cols["target_key"].type.length == 256
    assert cols["status"].type.length == 16
    assert cols["resolved_by"].type.length == 128


def test_conflict_review_foreign_keys_present():
    cols = ConflictReviewORM.__table__.columns
    existing_fks = {fk.column.table.name for fk in cols["existing_doc_id"].foreign_keys}
    incoming_fks = {fk.column.table.name for fk in cols["incoming_doc_id"].foreign_keys}
    assert existing_fks == {"documents"}
    assert incoming_fks == {"documents"}
    existing_chunk_fks = {fk.column.table.name for fk in cols["existing_chunk_id"].foreign_keys}
    incoming_chunk_fks = {fk.column.table.name for fk in cols["incoming_chunk_id"].foreign_keys}
    assert existing_chunk_fks == {"chunks"}
    assert incoming_chunk_fks == {"chunks"}


def test_conflict_review_resolved_at_has_timezone():
    cols = ConflictReviewORM.__table__.columns
    assert cols["resolved_at"].type.timezone is True
    assert cols["created_at"].type.timezone is True


def test_conflict_review_has_unique_composite():
    """Idempotency guard — re-running detection must NOT create duplicate
    rows for the same (entity, relation, target, chunk-pair)."""
    constraints = list(ConflictReviewORM.__table__.constraints)
    unique_names = {
        c.name for c in constraints
        if c.__class__.__name__ == "UniqueConstraint"
    }
    assert "uq_conflict_reviews_idempotent" in unique_names


# ── Migration metadata ─────────────────────────────────────────────────────


def _load_migration_module(name: str):
    """Same helper pattern as test_corpus_lifecycle_v2.py."""
    import importlib.util

    backend_root = Path(__file__).resolve().parents[2]
    path = backend_root / "alembic" / "versions" / f"{name}.py"
    assert path.exists(), f"migration file missing: {path}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def test_migration_0011_chains_from_0010():
    mig = _load_migration_module("0011_conflict_reviews")
    assert mig.revision == "0011_conflict_reviews"
    assert mig.down_revision == "0010_corpus_lifecycle_v2"


def test_migration_0011_upgrade_and_downgrade_callable():
    mig = _load_migration_module("0011_conflict_reviews")
    assert callable(mig.upgrade)
    assert callable(mig.downgrade)
