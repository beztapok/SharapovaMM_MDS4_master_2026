"""Phase 4 Sprint 2 — detect_conflicts orchestrator tests.

Approach: stub the Neo4j client with pre-canned query results so we can
test the orchestration logic (host-side dose parsing, severity routing,
auto-resolver application, idempotency via UNIQUE constraint) without
spinning up Neo4j in-process.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 2 step 5-9.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text as sql_text

from vetdoc_agent.application.detect_conflicts import (
    DetectReport,
    detect_conflicts,
)


# ── Stubs ───────────────────────────────────────────────────────────────────


@dataclass
class _StubClient:
    """Records each Cypher call + returns next-canned rows."""
    canned: dict[str, list[dict]]
    calls: list[tuple[str, dict]]

    async def execute(self, cypher: str, params: dict | None = None) -> list[dict]:
        self.calls.append((cypher, params or {}))
        # Match by detection-pattern fingerprint in the Cypher body so tests
        # don't need to know the exact whitespace.
        for marker, rows in self.canned.items():
            if marker in cypher:
                return rows
        return []


def _make_stub_client(canned: dict[str, list[dict]]) -> _StubClient:
    return _StubClient(canned=canned, calls=[])


# ── DB fixture (sqlite mimicking Postgres conflict_reviews + minimal docs/chunks) ──


def _seed_engine(tmp_path: Path):
    """sqlite with documents + chunks + chunk_metadata + conflict_reviews."""
    engine = create_engine(f"sqlite:///{tmp_path}/conflicts.db", future=True)
    with engine.begin() as conn:
        conn.execute(sql_text("""
            CREATE TABLE documents (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                published_year INTEGER,
                edition TEXT,
                authority_level TEXT
            )
        """))
        conn.execute(sql_text("""
            CREATE TABLE chunks (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                "index" INTEGER NOT NULL DEFAULT 0,
                text TEXT NOT NULL DEFAULT '',
                content_type TEXT NOT NULL DEFAULT 'text',
                page_start INTEGER NOT NULL DEFAULT 1,
                page_end INTEGER NOT NULL DEFAULT 1,
                heading_path TEXT NOT NULL DEFAULT '[]',
                validation_status TEXT NOT NULL DEFAULT 'approved'
            )
        """))
        conn.execute(sql_text("""
            CREATE TABLE chunk_metadata (
                chunk_id TEXT PRIMARY KEY,
                species TEXT NOT NULL DEFAULT '[]',
                topics TEXT NOT NULL DEFAULT '[]',
                drugs TEXT NOT NULL DEFAULT '[]',
                conditions TEXT NOT NULL DEFAULT '[]',
                relations TEXT NOT NULL DEFAULT '[]'
            )
        """))
        conn.execute(sql_text("""
            CREATE TABLE conflict_reviews (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                severity TEXT NOT NULL,
                entity_label TEXT NOT NULL,
                entity_key TEXT NOT NULL,
                relation_type TEXT NOT NULL,
                target_label TEXT,
                target_key TEXT,
                existing_doc_id TEXT NOT NULL,
                existing_chunk_id TEXT NOT NULL,
                existing_props TEXT NOT NULL,
                incoming_doc_id TEXT NOT NULL,
                incoming_chunk_id TEXT NOT NULL,
                incoming_props TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                resolution TEXT,
                resolved_by TEXT,
                resolved_at TEXT,
                note TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (entity_label, entity_key, relation_type,
                        target_key, existing_chunk_id, incoming_chunk_id)
            )
        """))
    return engine


def _seed_docs_and_chunks(engine, pairs):
    """Insert minimal document + chunk rows for each (doc_id, chunk_id) pair."""
    with engine.begin() as conn:
        for doc_id, title, year, auth, chunk_id in pairs:
            conn.execute(sql_text(
                "INSERT OR IGNORE INTO documents (id, title, published_year, authority_level) "
                "VALUES (:id, :t, :y, :a)"
            ), {"id": doc_id, "t": title, "y": year, "a": auth})
            conn.execute(sql_text(
                "INSERT OR IGNORE INTO chunks (id, document_id) VALUES (:c, :d)"
            ), {"c": chunk_id, "d": doc_id})


# ── DOSE conflict detection ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_dose_conflict_with_non_overlapping_ranges_flagged(tmp_path):
    """Drug → Species edge from two docs with non-overlapping mg/kg ranges
    must produce one conflict_reviews row with type='dose'."""
    engine = _seed_engine(tmp_path)
    doc_a, doc_b = str(uuid4()), str(uuid4())
    chunk_a, chunk_b = str(uuid4()), str(uuid4())
    _seed_docs_and_chunks(engine, [
        (doc_a, "BSAVA 8th", 2018, "textbook", chunk_a),
        (doc_b, "WSAVA 2024", 2024, "guideline", chunk_b),
    ])
    client = _make_stub_client({
        "DOSED_FOR_SPECIES": [{
            "entity_key": "amoxicillin",
            "target_key": "cat",
            "existing_doc_id": doc_a,
            "existing_chunk_id": chunk_a,
            "existing_props": {"context": "10 mg/kg PO q12h"},
            "incoming_doc_id": doc_b,
            "incoming_chunk_id": chunk_b,
            "incoming_props": {"context": "20 mg/kg PO q24h"},
        }],
    })

    report = await detect_conflicts(engine=engine, neo4j_client=client)

    assert report.conflicts_created == 1
    with engine.connect() as conn:
        rows = conn.execute(sql_text(
            "SELECT type, severity, entity_key, status FROM conflict_reviews"
        )).all()
    assert len(rows) == 1
    assert rows[0][0] == "dose"
    assert rows[0][1] == "HITL_REQUIRED"
    assert rows[0][2] == "amoxicillin"
    assert rows[0][3] == "pending"


@pytest.mark.asyncio
async def test_dose_conflict_with_overlapping_ranges_not_flagged(tmp_path):
    """[10-20] and [12-18] mg/kg same drug — within tolerance, NOT a conflict."""
    engine = _seed_engine(tmp_path)
    doc_a, doc_b = str(uuid4()), str(uuid4())
    chunk_a, chunk_b = str(uuid4()), str(uuid4())
    _seed_docs_and_chunks(engine, [
        (doc_a, "A", 2018, "guideline", chunk_a),
        (doc_b, "B", 2024, "guideline", chunk_b),
    ])
    client = _make_stub_client({
        "DOSED_FOR_SPECIES": [{
            "entity_key": "amoxicillin", "target_key": "cat",
            "existing_doc_id": doc_a, "existing_chunk_id": chunk_a,
            "existing_props": {"context": "10-20 mg/kg PO"},
            "incoming_doc_id": doc_b, "incoming_chunk_id": chunk_b,
            "incoming_props": {"context": "12-18 mg/kg PO"},
        }],
    })

    report = await detect_conflicts(engine=engine, neo4j_client=client)

    assert report.conflicts_created == 0


@pytest.mark.asyncio
async def test_dose_conflict_skipped_when_dose_unparseable(tmp_path):
    """If one side has no parseable dose, we can't compare — skip rather
    than emit a false positive."""
    engine = _seed_engine(tmp_path)
    doc_a, doc_b = str(uuid4()), str(uuid4())
    chunk_a, chunk_b = str(uuid4()), str(uuid4())
    _seed_docs_and_chunks(engine, [
        (doc_a, "A", 2018, None, chunk_a),
        (doc_b, "B", 2024, None, chunk_b),
    ])
    client = _make_stub_client({
        "DOSED_FOR_SPECIES": [{
            "entity_key": "amoxicillin", "target_key": "cat",
            "existing_doc_id": doc_a, "existing_chunk_id": chunk_a,
            "existing_props": {"context": "as directed by veterinarian"},
            "incoming_doc_id": doc_b, "incoming_chunk_id": chunk_b,
            "incoming_props": {"context": "20 mg/kg PO"},
        }],
    })
    report = await detect_conflicts(engine=engine, neo4j_client=client)
    assert report.conflicts_created == 0
    assert report.skipped_no_dose >= 1


# ── CONTRADICT mirror ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_contradict_indicated_vs_contraindicated_flagged(tmp_path):
    """Same Drug → same Condition: one source says INDICATED_FOR, another
    says CONTRAINDICATED_FOR. Always a HITL conflict."""
    engine = _seed_engine(tmp_path)
    doc_a, doc_b = str(uuid4()), str(uuid4())
    chunk_a, chunk_b = str(uuid4()), str(uuid4())
    _seed_docs_and_chunks(engine, [
        (doc_a, "BSAVA", 2018, "textbook", chunk_a),
        (doc_b, "WSAVA", 2024, "guideline", chunk_b),
    ])
    client = _make_stub_client({
        "INDICATED_FOR": [{
            "entity_key": "metronidazole", "target_key": "hepatic disease",
            "existing_doc_id": doc_a, "existing_chunk_id": chunk_a,
            "existing_props": {"context": "first-line therapy"},
            "incoming_doc_id": doc_b, "incoming_chunk_id": chunk_b,
            "incoming_props": {"context": "avoid in hepatic patients"},
        }],
    })

    report = await detect_conflicts(engine=engine, neo4j_client=client)

    assert report.conflicts_created == 1
    with engine.connect() as conn:
        row = conn.execute(sql_text(
            "SELECT type, severity FROM conflict_reviews"
        )).first()
    assert row[0] == "contradict"
    assert row[1] == "HITL_REQUIRED"


# ── CATEGORY mismatch (auto-resolved) ───────────────────────────────────────


@pytest.mark.asyncio
async def test_category_mismatch_is_auto_resolved(tmp_path):
    """Same drug, different category in two sources — low-stakes admin
    mismatch. severity=AUTO_RESOLVED, status set immediately, no chunk
    deprecation."""
    engine = _seed_engine(tmp_path)
    doc_a, doc_b = str(uuid4()), str(uuid4())
    chunk_a, chunk_b = str(uuid4()), str(uuid4())
    _seed_docs_and_chunks(engine, [
        (doc_a, "older", 2018, "textbook", chunk_a),
        (doc_b, "newer", 2024, "peer_reviewed", chunk_b),
    ])
    client = _make_stub_client({
        "CATEGORY_MISMATCH": [{
            "entity_key": "amoxicillin", "target_key": None,
            "existing_doc_id": doc_a, "existing_chunk_id": chunk_a,
            "existing_props": {"category": "antibiotic"},
            "incoming_doc_id": doc_b, "incoming_chunk_id": chunk_b,
            "incoming_props": {"category": "antibacterial"},
        }],
    })

    report = await detect_conflicts(engine=engine, neo4j_client=client)

    assert report.conflicts_created == 1
    assert report.auto_resolved == 1
    with engine.connect() as conn:
        row = conn.execute(sql_text(
            "SELECT type, severity, status, resolution FROM conflict_reviews"
        )).first()
    assert row[0] == "category"
    assert row[1] == "AUTO_RESOLVED"
    assert row[2] == "auto_resolved"
    # Resolution dict from auto_resolve: incoming peer_reviewed/2024 beats
    # existing textbook/2018 → existing archives, incoming current.
    import json
    res = json.loads(row[3])
    assert res == {"existing_action": "archive", "incoming_action": "current"}


# ── INTERACTION mismatch ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_interaction_mismatch_flagged(tmp_path):
    engine = _seed_engine(tmp_path)
    doc_a, doc_b = str(uuid4()), str(uuid4())
    chunk_a, chunk_b = str(uuid4()), str(uuid4())
    _seed_docs_and_chunks(engine, [
        (doc_a, "A", 2018, "guideline", chunk_a),
        (doc_b, "B", 2024, "peer_reviewed", chunk_b),
    ])
    client = _make_stub_client({
        "INTERACTS_WITH": [{
            "entity_key": "metronidazole", "target_key": "warfarin",
            "existing_doc_id": doc_a, "existing_chunk_id": chunk_a,
            "existing_props": {"context": "monitor INR closely"},
            "incoming_doc_id": doc_b, "incoming_chunk_id": chunk_b,
            "incoming_props": {"context": "avoid concurrent use"},
        }],
    })

    report = await detect_conflicts(engine=engine, neo4j_client=client)

    assert report.conflicts_created == 1
    with engine.connect() as conn:
        row = conn.execute(sql_text(
            "SELECT type, severity FROM conflict_reviews"
        )).first()
    assert row[0] == "interaction"
    assert row[1] == "HITL_REQUIRED"


# ── Idempotency ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_idempotent_rerun_does_not_duplicate_rows(tmp_path):
    """UNIQUE constraint prevents duplicate row when detector runs twice
    on the same conflict pair."""
    engine = _seed_engine(tmp_path)
    doc_a, doc_b = str(uuid4()), str(uuid4())
    chunk_a, chunk_b = str(uuid4()), str(uuid4())
    _seed_docs_and_chunks(engine, [
        (doc_a, "A", 2018, "textbook", chunk_a),
        (doc_b, "B", 2024, "guideline", chunk_b),
    ])
    canned = {
        "INDICATED_FOR": [{
            "entity_key": "metronidazole", "target_key": "hepatic disease",
            "existing_doc_id": doc_a, "existing_chunk_id": chunk_a,
            "existing_props": {"context": "first-line"},
            "incoming_doc_id": doc_b, "incoming_chunk_id": chunk_b,
            "incoming_props": {"context": "avoid"},
        }],
    }
    client1 = _make_stub_client(canned)
    client2 = _make_stub_client(canned)
    await detect_conflicts(engine=engine, neo4j_client=client1)
    second_report = await detect_conflicts(engine=engine, neo4j_client=client2)

    with engine.connect() as conn:
        count = conn.execute(sql_text(
            "SELECT COUNT(*) FROM conflict_reviews"
        )).scalar()
    assert count == 1
    assert second_report.conflicts_created == 0
    assert second_report.duplicates_skipped >= 1


# ── Empty case ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_no_conflicts_in_clean_corpus(tmp_path):
    """Live ESCCAP corpus baseline expectation — single doc, no internal
    contradictions, all Cypher patterns return zero rows."""
    engine = _seed_engine(tmp_path)
    client = _make_stub_client({})  # all queries return empty
    report = await detect_conflicts(engine=engine, neo4j_client=client)
    assert report.conflicts_created == 0
    assert report.auto_resolved == 0


# ── Scope filter ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_document_id_filter_passed_to_cypher(tmp_path):
    """When ``document_id`` is set, queries should filter for pairs that
    involve THAT document on either side."""
    engine = _seed_engine(tmp_path)
    client = _make_stub_client({})
    scope_doc = uuid4()
    await detect_conflicts(engine=engine, neo4j_client=client, document_id=scope_doc)
    # Every Cypher call must have $scope_doc_id param OR an inline filter.
    assert client.calls, "detector did not invoke Cypher"
    for _, params in client.calls:
        # implementation chooses param name; we accept either scope_doc_id or document_id
        assert "scope_doc_id" in params or "document_id" in params, (
            f"missing scope filter in params: {params}"
        )
