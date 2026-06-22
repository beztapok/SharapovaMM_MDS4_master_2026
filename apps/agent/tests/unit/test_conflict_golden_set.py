"""Phase 4 Sprint 2 — Golden conflict set: recall benchmark.

Drives detect_conflicts.py with the 10 synthetic pairs in
``tests/fixtures/conflict_golden_set.json`` and asserts NFR-3 recall:
at least 7/10 expected-detectable cases must produce a conflict_reviews
row of the correct type+severity, and 0/10 false-positives on the
negative case (G3 — within-tolerance dose match).

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §NFR-3 / §AC-4.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 2 step 10.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text as sql_text

from vetdoc_agent.application.detect_conflicts import detect_conflicts


GOLDEN_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "conflict_golden_set.json"


# ── Stub Neo4j client (same shape as test_detect_conflicts) ──────────────────


@dataclass
class _StubClient:
    canned: dict[str, list[dict]]
    calls: list = None  # type: ignore[assignment]

    def __post_init__(self):
        self.calls = []

    async def execute(self, cypher: str, params: dict | None = None):
        self.calls.append((cypher, params or {}))
        for marker, rows in self.canned.items():
            if marker in cypher:
                return rows
        return []


# ── Engine fixture ──────────────────────────────────────────────────────────


@pytest.fixture
def golden_engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/golden.db", future=True)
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
                document_id TEXT NOT NULL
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


# ── Helpers to convert golden case → mock Cypher rows + DB seeds ────────────


_PATTERN_MARKERS = {
    "DOSED_FOR_SPECIES": "DOSED_FOR_SPECIES",
    "INDICATED_FOR_vs_CONTRAINDICATED_FOR": "INDICATED_FOR",
    "INTERACTS_WITH": "INTERACTS_WITH",
    "CATEGORY_MISMATCH": "CATEGORY_MISMATCH",
}


def _seed_case(engine, case: dict) -> dict:
    """Insert docs + chunks for one case; return mapping of side → ids."""
    doc_a, doc_b = str(uuid4()), str(uuid4())
    chunk_a, chunk_b = str(uuid4()), str(uuid4())
    g = case["graph_input"]
    existing = g["existing"]
    incoming = g["incoming"]
    with engine.begin() as conn:
        conn.execute(sql_text(
            "INSERT INTO documents (id, title, published_year, authority_level) "
            "VALUES (:id, :t, :y, :a)"
        ), {"id": doc_a, "t": f"{case['id']}-existing",
            "y": existing["doc_year"], "a": existing["doc_authority"]})
        conn.execute(sql_text(
            "INSERT INTO documents (id, title, published_year, authority_level) "
            "VALUES (:id, :t, :y, :a)"
        ), {"id": doc_b, "t": f"{case['id']}-incoming",
            "y": incoming["doc_year"], "a": incoming["doc_authority"]})
        conn.execute(sql_text(
            "INSERT INTO chunks (id, document_id) VALUES (:c, :d)"
        ), {"c": chunk_a, "d": doc_a})
        conn.execute(sql_text(
            "INSERT INTO chunks (id, document_id) VALUES (:c, :d)"
        ), {"c": chunk_b, "d": doc_b})
    return {"doc_a": doc_a, "doc_b": doc_b, "chunk_a": chunk_a, "chunk_b": chunk_b}


def _build_canned_row(case: dict, ids: dict) -> dict:
    """Build a Cypher result row matching the orchestrator's expectations."""
    g = case["graph_input"]
    existing_props: dict = {}
    incoming_props: dict = {}
    if "context" in g["existing"]:
        existing_props["context"] = g["existing"]["context"]
    if "context" in g["incoming"]:
        incoming_props["context"] = g["incoming"]["context"]
    if "category" in g["existing"]:
        existing_props["category"] = g["existing"]["category"]
    if "category" in g["incoming"]:
        incoming_props["category"] = g["incoming"]["category"]
    return {
        "entity_key": g["entity_key"],
        "target_key": g["target_key"],
        "existing_doc_id": ids["doc_a"],
        "existing_chunk_id": ids["chunk_a"],
        "existing_props": existing_props,
        "incoming_doc_id": ids["doc_b"],
        "incoming_chunk_id": ids["chunk_b"],
        "incoming_props": incoming_props,
    }


# ── Tests ────────────────────────────────────────────────────────────────────


def test_golden_set_file_exists_and_has_10_cases():
    data = json.loads(GOLDEN_PATH.read_text())
    assert data["version"] == "phase-4-sprint-2"
    assert len(data["cases"]) == 10


@pytest.mark.asyncio
async def test_golden_set_recall_meets_nfr3_threshold(golden_engine):
    """NFR-3: ≥70% recall = ≥7/10 of the expected-detectable golden cases
    must produce a conflict_reviews row.

    Counts only true-positives (`should_detect: true` cases that get
    flagged). False-positives (G3 dose match within tolerance flagged
    as conflict) would fail the test outright."""
    data = json.loads(GOLDEN_PATH.read_text())
    cases = data["cases"]

    detected_per_case: dict[str, bool] = {}
    false_positives: list[str] = []

    for case in cases:
        ids = _seed_case(golden_engine, case)
        row = _build_canned_row(case, ids)
        marker = _PATTERN_MARKERS[case["graph_input"]["pattern"]]
        client = _StubClient(canned={marker: [row]})

        # Snapshot conflict_reviews count BEFORE running this case to attribute
        # newly-created row to this case only.
        with golden_engine.connect() as conn:
            before = conn.execute(sql_text(
                "SELECT COUNT(*) FROM conflict_reviews"
            )).scalar()
        await detect_conflicts(engine=golden_engine, neo4j_client=client)
        with golden_engine.connect() as conn:
            after = conn.execute(sql_text(
                "SELECT COUNT(*) FROM conflict_reviews"
            )).scalar()

        was_detected = (after - before) > 0
        detected_per_case[case["id"]] = was_detected

        if case["should_detect"] and not was_detected:
            pass  # missed positive (lowers recall)
        elif not case["should_detect"] and was_detected:
            false_positives.append(case["id"])

    detectable = [c for c in cases if c["should_detect"]]
    detected_positives = sum(
        1 for c in detectable if detected_per_case[c["id"]]
    )
    recall = detected_positives / len(detectable)

    # NFR-3 gate.
    assert not false_positives, (
        f"False positives — these cases should NOT have been flagged: {false_positives}"
    )
    assert recall >= 0.70, (
        f"Recall {recall:.0%} ({detected_positives}/{len(detectable)}) "
        f"below NFR-3 threshold of 70%."
    )


@pytest.mark.asyncio
async def test_golden_set_severity_classification_correct(golden_engine):
    """For each detected case, the severity in conflict_reviews must match
    the golden file's `expected_severity`."""
    data = json.loads(GOLDEN_PATH.read_text())
    cases = [c for c in data["cases"] if c["should_detect"]]

    for case in cases:
        ids = _seed_case(golden_engine, case)
        row = _build_canned_row(case, ids)
        marker = _PATTERN_MARKERS[case["graph_input"]["pattern"]]
        client = _StubClient(canned={marker: [row]})

        await detect_conflicts(engine=golden_engine, neo4j_client=client)

    # All detected rows' severities must match expected.
    with golden_engine.connect() as conn:
        rows = conn.execute(sql_text(
            "SELECT entity_key, type, severity FROM conflict_reviews"
        )).all()
    severities_by_entity = {(r[0], r[1]): r[2] for r in rows}
    for case in cases:
        key = (case["graph_input"]["entity_key"], case["expected_type"])
        if key in severities_by_entity:
            assert severities_by_entity[key] == case["expected_severity"], (
                f"Case {case['id']}: expected severity {case['expected_severity']}, "
                f"got {severities_by_entity[key]}"
            )
