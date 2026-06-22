"""Phase 4 Sprint 0 — corpus lifecycle v2 schema tests.

Verifies that migration 0010 added:
  documents.supersedes_doc_id (UUID NULL, FK → documents.id ON DELETE SET NULL)
  documents.publisher (VARCHAR(128) NULL)
  CHECK constraint on documents.authority_level (closed 4-value enum + NULL)
  chunks.deprecated_at (TIMESTAMP TZ NULL)
  chunks.superseded_by_chunk_id (UUID NULL, FK → chunks.id ON DELETE SET NULL)
  idx_chunks_deprecated (partial index)

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-1, AC-1, AC-2.
"""

from __future__ import annotations

from pathlib import Path

from vetdoc.infrastructure.db.models import ChunkORM, DocumentORM


# ── Document schema ─────────────────────────────────────────────────────────


def test_documentorm_has_phase4_lifecycle_columns():
    cols = DocumentORM.__table__.columns
    assert "supersedes_doc_id" in cols
    assert "publisher" in cols
    # Phase 3 columns must still exist
    assert "published_year" in cols
    assert "edition" in cols
    assert "authority_level" in cols


def test_documentorm_phase4_columns_nullable():
    cols = DocumentORM.__table__.columns
    assert cols["supersedes_doc_id"].nullable is True
    assert cols["publisher"].nullable is True


def test_documentorm_publisher_capped_at_128_chars():
    publisher_col = DocumentORM.__table__.columns["publisher"]
    assert publisher_col.type.length == 128


def test_documentorm_supersedes_doc_id_self_reference():
    """FK on documents.id with ON DELETE SET NULL — when a superseded
    doc is deleted, the linking column auto-nulls instead of cascading."""
    cols = DocumentORM.__table__.columns
    fks = cols["supersedes_doc_id"].foreign_keys
    assert len(fks) == 1
    fk = next(iter(fks))
    assert fk.column.table.name == "documents"
    assert fk.ondelete == "SET NULL"


def test_documentorm_has_published_month_column():
    """Alembic 0013 refinement — same-year tiebreak for auto-resolver."""
    cols = DocumentORM.__table__.columns
    assert "published_month" in cols
    assert cols["published_month"].nullable is True


# ── Chunk schema ────────────────────────────────────────────────────────────


def test_chunkorm_has_deprecation_columns():
    cols = ChunkORM.__table__.columns
    assert "deprecated_at" in cols
    assert "superseded_by_chunk_id" in cols


def test_chunkorm_deprecation_columns_nullable():
    cols = ChunkORM.__table__.columns
    assert cols["deprecated_at"].nullable is True
    assert cols["superseded_by_chunk_id"].nullable is True


def test_chunkorm_deprecated_at_has_timezone():
    """DateTime(timezone=True) — timestamps stored in UTC + offset."""
    col = ChunkORM.__table__.columns["deprecated_at"]
    assert col.type.timezone is True


def test_chunkorm_superseded_by_self_reference_set_null():
    cols = ChunkORM.__table__.columns
    fks = cols["superseded_by_chunk_id"].foreign_keys
    assert len(fks) == 1
    fk = next(iter(fks))
    assert fk.column.table.name == "chunks"
    assert fk.ondelete == "SET NULL"


# ── Migration metadata ─────────────────────────────────────────────────────


def _load_migration_module(name: str):
    """Same helper as Phase 3 test — alembic/versions/ isn't a package."""
    import importlib.util

    backend_root = Path(__file__).resolve().parents[2]
    path = backend_root / "alembic" / "versions" / f"{name}.py"
    assert path.exists(), f"migration file missing: {path}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def test_migration_0010_chains_from_0009():
    mig = _load_migration_module("0010_corpus_lifecycle_v2")
    assert mig.revision == "0010_corpus_lifecycle_v2"
    assert mig.down_revision == "0009_corpus_lifecycle_hooks"


def test_migration_0010_authority_levels_constant_matches_spec():
    """AUTHORITY_LEVELS in migration must match spec §6 Q3 exactly."""
    mig = _load_migration_module("0010_corpus_lifecycle_v2")
    assert mig.AUTHORITY_LEVELS == (
        "peer_reviewed", "guideline", "textbook", "clinic_internal",
    )


def test_migration_0010_upgrade_and_downgrade_callable():
    mig = _load_migration_module("0010_corpus_lifecycle_v2")
    assert callable(mig.upgrade)
    assert callable(mig.downgrade)


# ── Migration 0013 — published_month refinement ────────────────────────────


def test_migration_0013_chains_from_0012():
    mig = _load_migration_module("0013_lifecycle_published_month")
    assert mig.revision == "0013_lifecycle_published_month"
    assert mig.down_revision == "0012_taxonomy_suggestions"


def test_migration_0013_upgrade_and_downgrade_callable():
    mig = _load_migration_module("0013_lifecycle_published_month")
    assert callable(mig.upgrade)
    assert callable(mig.downgrade)
