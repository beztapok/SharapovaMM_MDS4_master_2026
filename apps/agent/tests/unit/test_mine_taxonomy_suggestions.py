"""Phase 4 Sprint 5 — mine_taxonomy_suggestions end-to-end.

sqlite-backed fixture: documents + chunks + chunk_metadata +
taxonomy_aliases_dynamic + taxonomy_suggestions. The mining job scans
chunk_metadata, filters known-canonical values, clusters the unknown
remainder, and inserts pending suggestions.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import numpy as np
import pytest
from sqlalchemy import create_engine, text as sql_text

from vetdoc_agent.application import mine_taxonomy_suggestions as mts
from vetdoc_agent.core import taxonomy_clustering as tc
from vetdoc_agent.infrastructure.taxonomy_alias_repo import invalidate_cache


def _normalize(vec: list[float]) -> list[float]:
    arr = np.array(vec, dtype=np.float32)
    n = float(np.linalg.norm(arr))
    if n == 0:
        return list(arr)
    return list(arr / n)


@pytest.fixture
def mining_engine(tmp_path, monkeypatch) -> Iterator:
    """Minimal sqlite with the four tables the mining job touches."""
    engine = create_engine(f"sqlite:///{tmp_path}/mine.db", future=True)
    with engine.begin() as conn:
        conn.execute(sql_text("""
            CREATE TABLE documents (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL
            )
        """))
        conn.execute(sql_text("""
            CREATE TABLE chunks (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                validation_status TEXT NOT NULL
            )
        """))
        conn.execute(sql_text("""
            CREATE TABLE chunk_metadata (
                chunk_id TEXT PRIMARY KEY,
                drugs TEXT NOT NULL DEFAULT '[]',
                conditions TEXT NOT NULL DEFAULT '[]'
            )
        """))
        conn.execute(sql_text("""
            CREATE TABLE taxonomy_aliases_dynamic (
                id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL,
                raw_value TEXT NOT NULL,
                canonical TEXT NOT NULL
            )
        """))
        conn.execute(sql_text("""
            CREATE TABLE taxonomy_suggestions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                cluster_members TEXT NOT NULL,
                suggested_canonical TEXT NOT NULL,
                approved_canonical TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                source_run_id TEXT,
                source_doc_ids TEXT NOT NULL DEFAULT '[]',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                resolved_at TIMESTAMP,
                resolved_by TEXT,
                note TEXT
            )
        """))
    invalidate_cache()
    yield engine
    invalidate_cache()
    engine.dispose()


def _seed_chunk(
    engine, *, chunk_id: str, doc_id: str,
    drugs: list[dict] | None = None,
    conditions: list[dict] | None = None,
):
    with engine.begin() as conn:
        conn.execute(
            sql_text("INSERT OR IGNORE INTO documents (id, title) VALUES (:id, :t)"),
            {"id": doc_id, "t": f"doc-{doc_id}"},
        )
        conn.execute(
            sql_text(
                "INSERT INTO chunks (id, document_id, validation_status) "
                "VALUES (:id, :d, 'approved')",
            ),
            {"id": chunk_id, "d": doc_id},
        )
        conn.execute(
            sql_text(
                "INSERT INTO chunk_metadata (chunk_id, drugs, conditions) "
                "VALUES (:id, :d, :c)",
            ),
            {
                "id": chunk_id,
                "d": json.dumps(drugs or []),
                "c": json.dumps(conditions or []),
            },
        )


def _stub_embed(value_map):
    def stub(values: list[str]) -> np.ndarray:
        rows = []
        for v in values:
            key = v.lower().strip()
            if key not in value_map:
                pytest.fail(f"un-stubbed value: {v!r}")
            rows.append(_normalize(value_map[key]))
        return np.array(rows, dtype=np.float32)
    return stub


# ── Filter behaviour ────────────────────────────────────────────────────────


def test_known_static_values_are_skipped(mining_engine, monkeypatch):
    """amoxicillin / UTI hit the static dict → NOT clustered as unknown."""
    _seed_chunk(
        mining_engine, chunk_id="c1", doc_id="d1",
        drugs=[{"name_en": "amoxicillin"}],  # static DRUG_ALIASES
        conditions=[{"name_en": "UTI"}],     # static CONDITION_ALIASES
    )
    _seed_chunk(
        mining_engine, chunk_id="c2", doc_id="d1",
        drugs=[{"name_en": "amoxycillin"}],  # static DRUG_ALIASES too
        conditions=[{"name_en": "cystitis"}],  # static
    )
    monkeypatch.setattr(tc, "_embed_values", _stub_embed({}))
    report = mts.mine(mining_engine)
    assert report.drug_values_total == 2
    assert report.drug_values_unknown == 0
    assert report.condition_values_unknown == 0
    assert report.suggestions_inserted == 0


def test_overlay_takes_precedence_over_static(mining_engine, monkeypatch):
    """If overlay marks a value as known, mining must NOT classify it as unknown."""
    with mining_engine.begin() as conn:
        conn.execute(
            sql_text(
                "INSERT INTO taxonomy_aliases_dynamic (kind, raw_value, canonical) "
                "VALUES ('condition', 'hd', 'hip dysplasia')",
            ),
        )
    _seed_chunk(
        mining_engine, chunk_id="c1", doc_id="d1",
        conditions=[{"name_en": "HD"}],
    )
    monkeypatch.setattr(tc, "_embed_values", _stub_embed({}))
    report = mts.mine(mining_engine)
    assert report.condition_values_unknown == 0


def test_singleton_unknown_does_not_make_a_cluster(mining_engine, monkeypatch):
    _seed_chunk(
        mining_engine, chunk_id="c1", doc_id="d1",
        conditions=[{"name_en": "novel-condition-x"}],
    )
    monkeypatch.setattr(
        tc, "_embed_values", _stub_embed({"novel-condition-x": [1.0, 0.0]}),
    )
    report = mts.mine(mining_engine)
    assert report.condition_values_unknown == 1
    assert report.clusters_condition == 0
    assert report.suggestions_inserted == 0


# ── Successful cluster + insert ─────────────────────────────────────────────


def test_msk_variants_produce_one_pending_suggestion(mining_engine, monkeypatch):
    # Two chunks mention "hip dysplasia" (the bare canonical form) — making
    # it the most frequent. canine + HD appear once each.
    _seed_chunk(
        mining_engine, chunk_id="c1", doc_id="d1",
        conditions=[{"name_en": "hip dysplasia"}],
    )
    _seed_chunk(
        mining_engine, chunk_id="c1b", doc_id="d1",
        conditions=[{"name_en": "hip dysplasia"}],
    )
    _seed_chunk(
        mining_engine, chunk_id="c2", doc_id="d1",
        conditions=[{"name_en": "canine hip dysplasia"}],
    )
    _seed_chunk(
        mining_engine, chunk_id="c3", doc_id="d2",
        conditions=[{"name_en": "HD"}],
    )
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed(
            {
                "hip dysplasia": [0.95, 0.0],
                "canine hip dysplasia": [0.93, 0.1],
                "hd": [0.92, 0.05],
            },
        ),
    )
    report = mts.mine(mining_engine)
    assert report.clusters_condition == 1
    assert report.suggestions_inserted == 1

    # Inspect the row.
    with mining_engine.connect() as conn:
        rows = conn.execute(
            sql_text(
                "SELECT kind, cluster_members, suggested_canonical, status, "
                "source_doc_ids FROM taxonomy_suggestions"
            ),
        ).all()
    assert len(rows) == 1
    kind, members_json, suggested, status, source_doc_ids_json = rows[0]
    assert kind == "condition"
    assert status == "pending"
    members = json.loads(members_json)
    member_values = {m["value"] for m in members}
    assert member_values == {"hip dysplasia", "canine hip dysplasia", "HD"}
    # Most frequent (hip dysplasia from c1) wins.
    assert suggested == "hip dysplasia"
    source_doc_ids = json.loads(source_doc_ids_json)
    assert set(source_doc_ids) == {"d1", "d2"}


def test_per_member_sample_chunk_ids_capped(mining_engine, monkeypatch):
    """Member with 5 sample chunks should only keep first 3 (UI preview cap)."""
    for i in range(5):
        _seed_chunk(
            mining_engine, chunk_id=f"c{i}", doc_id="d1",
            conditions=[{"name_en": "hip dysplasia"}],
        )
    _seed_chunk(
        mining_engine, chunk_id="c-canine", doc_id="d2",
        conditions=[{"name_en": "canine hip dysplasia"}],
    )
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed(
            {
                "hip dysplasia": [0.95, 0.0],
                "canine hip dysplasia": [0.93, 0.1],
            },
        ),
    )
    report = mts.mine(mining_engine)
    assert report.suggestions_inserted == 1
    with mining_engine.connect() as conn:
        members_json = conn.execute(
            sql_text("SELECT cluster_members FROM taxonomy_suggestions LIMIT 1"),
        ).scalar()
    members = json.loads(members_json)
    hd_member = next(m for m in members if m["value"] == "hip dysplasia")
    # Capped at SAMPLE_CHUNK_IDS_PER_MEMBER=3 even though 5 chunks contributed.
    assert len(hd_member["sample_chunk_ids"]) == 3
    # Count reflects ALL 5 occurrences though.
    assert hd_member["count"] == 5


# ── Idempotency ─────────────────────────────────────────────────────────────


def test_rerun_with_same_data_skips_duplicate(mining_engine, monkeypatch):
    _seed_chunk(
        mining_engine, chunk_id="c1", doc_id="d1",
        conditions=[{"name_en": "hip dysplasia"}, {"name_en": "HD"}],
    )
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed(
            {
                "hip dysplasia": [0.95, 0.0],
                "hd": [0.92, 0.05],
            },
        ),
    )
    first = mts.mine(mining_engine)
    second = mts.mine(mining_engine)
    assert first.suggestions_inserted == 1
    assert second.suggestions_inserted == 0
    assert second.suggestions_skipped_duplicate == 1
    with mining_engine.connect() as conn:
        cnt = conn.execute(
            sql_text("SELECT COUNT(*) FROM taxonomy_suggestions"),
        ).scalar()
    assert cnt == 1


def test_resolved_row_does_not_block_new_pending(mining_engine, monkeypatch):
    """If a suggestion has been approved/rejected/archived, it shouldn't
    de-duplicate against a fresh pending cluster — the curator may want
    a second look (e.g. archived → unapproved values resurface)."""
    # Pre-insert a NON-pending row with the same member signature.
    with mining_engine.begin() as conn:
        conn.execute(
            sql_text("""
                INSERT INTO taxonomy_suggestions
                (kind, cluster_members, suggested_canonical, status)
                VALUES (
                    'condition',
                    :members,
                    'hip dysplasia',
                    'archived'
                )
            """),
            {
                "members": json.dumps(
                    [
                        {"value": "hip dysplasia", "count": 1, "sample_chunk_ids": []},
                        {"value": "HD", "count": 1, "sample_chunk_ids": []},
                    ],
                ),
            },
        )
    _seed_chunk(
        mining_engine, chunk_id="c1", doc_id="d1",
        conditions=[{"name_en": "hip dysplasia"}, {"name_en": "HD"}],
    )
    monkeypatch.setattr(
        tc,
        "_embed_values",
        _stub_embed(
            {
                "hip dysplasia": [0.95, 0.0],
                "hd": [0.92, 0.05],
            },
        ),
    )
    report = mts.mine(mining_engine)
    # Archived row doesn't block — new pending row inserted.
    assert report.suggestions_inserted == 1


# ── Auto-archive sweep ──────────────────────────────────────────────────────


def test_archive_stale_pending_older_than_60d(mining_engine):
    """Insert two rows: one fresh, one 70 days old. Sweep archives only the old."""
    with mining_engine.begin() as conn:
        conn.execute(
            sql_text("""
                INSERT INTO taxonomy_suggestions
                (kind, cluster_members, suggested_canonical, status, created_at)
                VALUES
                    ('drug', '[]', 'fresh', 'pending', datetime('now')),
                    ('drug', '[]', 'old',   'pending', datetime('now', '-70 days'))
            """),
        )
    moved = mts.archive_stale_suggestions(mining_engine, older_than_days=60)
    assert moved == 1
    with mining_engine.connect() as conn:
        statuses = dict(
            conn.execute(
                sql_text(
                    "SELECT suggested_canonical, status FROM taxonomy_suggestions",
                ),
            ).all(),
        )
    assert statuses["old"] == "archived"
    assert statuses["fresh"] == "pending"


def test_archive_sweep_idempotent(mining_engine):
    with mining_engine.begin() as conn:
        conn.execute(
            sql_text("""
                INSERT INTO taxonomy_suggestions
                (kind, cluster_members, suggested_canonical, status, created_at)
                VALUES ('drug', '[]', 'old', 'pending', datetime('now', '-100 days'))
            """),
        )
    first = mts.archive_stale_suggestions(mining_engine, older_than_days=60)
    second = mts.archive_stale_suggestions(mining_engine, older_than_days=60)
    assert first == 1
    assert second == 0  # already archived — sweep is no-op
