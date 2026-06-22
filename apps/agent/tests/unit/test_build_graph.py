"""Phase 3 Sprint 2 — Build graph use-case unit tests.

Uses sqlite + a fake ``GraphRepository`` (records every call) so we
exercise the orchestration without a live Neo4j. The repository's own
unit tests + the Sprint 2 integration test cover real Cypher.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, text as sql_text

from vetdoc_agent.application.build_graph import (
    _entity_endpoint_key,
    _heading_path_last,
    build_graph,
)


# ── Helpers — pure functions ────────────────────────────────────────────────


def test_heading_path_last_returns_last_segment():
    assert _heading_path_last(["Ch 1", "1.2", "Amoxicillin"]) == "Amoxicillin"
    assert _heading_path_last('["Ch 1", "1.2"]') == "1.2"
    assert _heading_path_last([]) is None
    assert _heading_path_last(None) is None
    assert _heading_path_last("not json") is None


def test_entity_endpoint_key_resolves_species_via_taxonomy():
    """Species values get normalized — Phase 1 invariant #2."""
    assert _entity_endpoint_key("species", "кіт") == ("Species", "cat")
    assert _entity_endpoint_key("species", "cat") == ("Species", "cat")
    assert _entity_endpoint_key("species", "feline") == ("Species", "cat")


def test_entity_endpoint_key_drops_unknown_species():
    assert _entity_endpoint_key("species", "tribble") is None


def test_entity_endpoint_key_returns_canonical_for_drug_condition():
    """Drug / condition pass through normalize_drug/condition (Phase 4
    Sprint 1). Already-canonical names stay unchanged; aliases collapse.
    See test_build_graph_normalize.py for the alias-collapse cases.
    """
    assert _entity_endpoint_key("drug", "amoxicillin") == ("Drug", "amoxicillin")
    assert _entity_endpoint_key("condition", "urinary tract infection") == (
        "Condition", "urinary tract infection",
    )


def test_entity_endpoint_key_drops_unknown_entity_type():
    assert _entity_endpoint_key("topic", "anything") is None
    assert _entity_endpoint_key("", "x") is None
    assert _entity_endpoint_key(None, "x") is None


def test_entity_endpoint_key_drops_empty_values():
    assert _entity_endpoint_key("drug", "") is None
    assert _entity_endpoint_key("species", None) is None


# ── DB fixture ──────────────────────────────────────────────────────────────


@pytest.fixture
def seeded_engine(tmp_path):
    """sqlite with documents/chunks/chunk_metadata mimicking Postgres."""
    engine = create_engine(f"sqlite:///{tmp_path}/test.db", future=True)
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
                "index" INTEGER NOT NULL,
                text TEXT NOT NULL,
                content_type TEXT NOT NULL DEFAULT 'text',
                page_start INTEGER NOT NULL,
                page_end INTEGER NOT NULL,
                heading_path TEXT NOT NULL DEFAULT '[]',
                validation_status TEXT NOT NULL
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

        # Doc with lifecycle hooks (Phase 4 prep)
        conn.execute(sql_text("""
            INSERT INTO documents (id, title, published_year, edition, authority_level)
            VALUES ('doc-A', 'BSAVA Manual', 2018, '8th ed.', 'peer_reviewed')
        """))
        # Doc without lifecycle hooks
        conn.execute(sql_text("""
            INSERT INTO documents (id, title) VALUES ('doc-B', 'Clinic protocol')
        """))

        # Chunk 1: drugs + conditions + relation
        conn.execute(sql_text("""
            INSERT INTO chunks (id, document_id, "index", text, page_start, page_end, heading_path, validation_status)
            VALUES ('chunk-1', 'doc-A', 0, 'amox for UTI', 287, 288,
                    '["Antibiotics","Amoxicillin"]', 'approved')
        """))
        conn.execute(sql_text("""
            INSERT INTO chunk_metadata (chunk_id, species, topics, drugs, conditions, relations)
            VALUES ('chunk-1',
                '["cat"]',
                '["pharmacology"]',
                '[{"name_en":"amoxicillin","name_uk":"амоксицилін","category":"antibiotic","mentioned_as":"indication"}]',
                '[{"name_en":"urinary tract infection","role":"indication"}]',
                '[{"from_type":"drug","from_value":"amoxicillin","relation":"indicated_for","to_type":"condition","to_value":"urinary tract infection","context":"first-line"}]'
            )
        """))
        # Chunk 2: same relation from a different doc — must produce SECOND edge
        # (multi-source preservation for Phase 4 history)
        conn.execute(sql_text("""
            INSERT INTO chunks (id, document_id, "index", text, page_start, page_end, validation_status)
            VALUES ('chunk-2', 'doc-B', 0, 'amox for UTI v2', 12, 12, 'approved')
        """))
        conn.execute(sql_text("""
            INSERT INTO chunk_metadata (chunk_id, drugs, conditions, relations)
            VALUES ('chunk-2',
                '[{"name_en":"amoxicillin","category":"antibiotic","mentioned_as":"indication"}]',
                '[{"name_en":"urinary tract infection","role":"indication"}]',
                '[{"from_type":"drug","from_value":"amoxicillin","relation":"indicated_for","to_type":"condition","to_value":"urinary tract infection","context":"different source"}]'
            )
        """))
        # Chunk 3: non-approved → must be skipped
        conn.execute(sql_text("""
            INSERT INTO chunks (id, document_id, "index", text, page_start, page_end, validation_status)
            VALUES ('chunk-3', 'doc-A', 1, 'not approved', 100, 100, 'pending')
        """))
        conn.execute(sql_text("""
            INSERT INTO chunk_metadata (chunk_id, drugs)
            VALUES ('chunk-3', '[{"name_en":"forbidden","category":"other","mentioned_as":"indication"}]')
        """))
        # Chunk 4: relation with unknown species endpoint → must be skipped
        conn.execute(sql_text("""
            INSERT INTO chunks (id, document_id, "index", text, page_start, page_end, validation_status)
            VALUES ('chunk-4', 'doc-A', 2, 'x', 50, 50, 'approved')
        """))
        conn.execute(sql_text("""
            INSERT INTO chunk_metadata (chunk_id, relations)
            VALUES ('chunk-4',
                '[{"from_type":"drug","from_value":"x","relation":"indicated_for","to_type":"species","to_value":"tribble"}]'
            )
        """))
    yield engine
    engine.dispose()


class FakeRepo:
    """In-memory stand-in for GraphRepository — records every call."""

    def __init__(self):
        self.entities_upserted: list[tuple[str, str, dict]] = []
        self.chunks_upserted: list[dict] = []
        self.mentioned_in_edges: list[tuple[str, str, str, dict]] = []
        self.relation_edges: list[dict] = []
        self.cleared = False

    async def clear_all(self) -> None:
        self.cleared = True
        # reset state to mimic real DETACH DELETE
        self.entities_upserted.clear()
        self.chunks_upserted.clear()
        self.mentioned_in_edges.clear()
        self.relation_edges.clear()

    async def upsert_entity(self, label: str, key: str, props: dict) -> str:
        self.entities_upserted.append((label, key, props))
        return key

    async def upsert_chunk(self, props: dict) -> str:
        self.chunks_upserted.append(props)
        return props["chunk_id"]

    async def upsert_mentioned_in(self, label: str, key: str, chunk_id: str, props: dict) -> None:
        self.mentioned_in_edges.append((label, key, chunk_id, props))

    async def upsert_relation(
        self, *, from_label, from_key, relation, to_label, to_key,
        edge_props, source_doc_id, source_chunk_id,
    ) -> None:
        self.relation_edges.append({
            "from_label": from_label,
            "from_key": from_key,
            "relation": relation,
            "to_label": to_label,
            "to_key": to_key,
            "edge_props": edge_props,
            "source_doc_id": source_doc_id,
            "source_chunk_id": source_chunk_id,
        })

    async def stats(self) -> dict[str, int]:
        return {"nodes": len(self.entities_upserted) + len(self.chunks_upserted),
                "edges": len(self.mentioned_in_edges) + len(self.relation_edges)}

    async def stats_by_label(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for label, _, _ in self.entities_upserted:
            out[label] = out.get(label, 0) + 1
        out["Chunk"] = len(self.chunks_upserted)
        return out

    async def edges_by_type(self) -> dict[str, int]:
        out = {"MENTIONED_IN": len(self.mentioned_in_edges)}
        for rel in self.relation_edges:
            t = rel["relation"].upper()
            out[t] = out.get(t, 0) + 1
        return out


# ── Tests ────────────────────────────────────────────────────────────────────


async def test_skips_non_approved_chunks(seeded_engine, tmp_path):
    repo = FakeRepo()
    report = await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)
    # chunk-3 is pending — must not appear anywhere
    assert all(c["chunk_id"] != "chunk-3" for c in repo.chunks_upserted)
    # the "forbidden" drug from chunk-3 must NOT be upserted
    assert not any(label == "Drug" and key == "forbidden" for label, key, _ in repo.entities_upserted)
    # report counts only approved chunks
    assert report.chunks_seen == 3  # chunk-1, chunk-2, chunk-4 — all approved


async def test_multiple_sources_of_same_relation_kept_as_distinct_edges(seeded_engine, tmp_path):
    """spec.md §FR-8: edges with different source_chunk_id stay separate."""
    repo = FakeRepo()
    report = await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)
    indicated_for_edges = [
        e for e in repo.relation_edges
        if e["from_key"] == "amoxicillin"
        and e["to_key"] == "urinary tract infection"
        and e["relation"] == "indicated_for"
    ]
    # chunk-1 + chunk-2 both emit the same relation → 2 edge rows preserved
    assert len(indicated_for_edges) == 2
    sources = {e["source_chunk_id"] for e in indicated_for_edges}
    assert sources == {"chunk-1", "chunk-2"}


async def test_lifecycle_hook_properties_carried_into_edge(seeded_engine, tmp_path):
    """spec.md §FR-8: published_year / edition / authority_level land on edges."""
    repo = FakeRepo()
    await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)

    chunk1_edges = [
        e for e in repo.relation_edges if e["source_chunk_id"] == "chunk-1"
    ]
    assert chunk1_edges
    props = chunk1_edges[0]["edge_props"]
    # chunk-1 belongs to doc-A which has all 3 lifecycle hooks
    assert props["published_year"] == 2018
    assert props["edition"] == "8th ed."
    assert props["authority_level"] == "peer_reviewed"
    assert props["source_doc_title"] == "BSAVA Manual"


async def test_lifecycle_hooks_absent_when_document_has_no_year(seeded_engine, tmp_path):
    """doc-B has no published_year — edge property MUST NOT appear."""
    repo = FakeRepo()
    await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)

    chunk2_edges = [
        e for e in repo.relation_edges if e["source_chunk_id"] == "chunk-2"
    ]
    assert chunk2_edges
    props = chunk2_edges[0]["edge_props"]
    assert "published_year" not in props
    assert "edition" not in props
    assert "authority_level" not in props
    # source_doc_id + source_doc_title still present
    assert props["source_doc_id"] == "doc-B"


async def test_relations_with_unknown_species_endpoint_are_skipped(seeded_engine, tmp_path):
    """chunk-4 emits a relation to species=tribble — must be dropped."""
    repo = FakeRepo()
    report = await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)
    assert report.relations_skipped_endpoint_missing >= 1
    assert all(e.get("to_key") != "tribble" for e in repo.relation_edges)


async def test_species_normalized_through_taxonomy(seeded_engine, tmp_path):
    """chunk_metadata.species values are already normalized — but graph builder
    must use the canonical key for species nodes."""
    repo = FakeRepo()
    await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)
    species_upserts = [k for label, k, _ in repo.entities_upserted if label == "Species"]
    assert "cat" in species_upserts


async def test_mentioned_in_emitted_for_every_entity_in_a_chunk(seeded_engine, tmp_path):
    repo = FakeRepo()
    await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)
    # chunk-1 has 1 species + 1 topic + 1 drug + 1 condition = 4 MENTIONED_IN
    chunk1_mentions = [m for m in repo.mentioned_in_edges if m[2] == "chunk-1"]
    assert len(chunk1_mentions) == 4
    labels_mentioning_chunk1 = {m[0] for m in chunk1_mentions}
    assert labels_mentioning_chunk1 == {"Drug", "Condition", "Species", "Topic"}


async def test_clear_first_wipes_graph_before_rebuild(seeded_engine, tmp_path):
    repo = FakeRepo()
    report = await build_graph(
        engine=seeded_engine, repo=repo, clear_first=True, snapshot_dir=tmp_path,
    )
    assert repo.cleared is True
    assert report.cleared_before_build is True


async def test_idempotent_rerun_produces_same_counts(seeded_engine, tmp_path):
    """NFR-4: 2 sequential builds → identical entity/edge counts (since we
    MERGE everything). The FakeRepo doesn't actually dedupe, so we compare
    BEFORE vs AFTER stats_by_label snapshots taken from the real-call list."""
    # First build
    repo1 = FakeRepo()
    await build_graph(engine=seeded_engine, repo=repo1, snapshot_dir=tmp_path)
    entities_first = sorted({(l, k) for l, k, _ in repo1.entities_upserted})
    relations_first = len(repo1.relation_edges)

    # Second build (same inputs)
    repo2 = FakeRepo()
    await build_graph(engine=seeded_engine, repo=repo2, snapshot_dir=tmp_path)
    entities_second = sorted({(l, k) for l, k, _ in repo2.entities_upserted})
    relations_second = len(repo2.relation_edges)

    assert entities_first == entities_second
    assert relations_first == relations_second


async def test_snapshot_file_written_with_iso_filename(seeded_engine, tmp_path):
    repo = FakeRepo()
    await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)
    snapshots = list(tmp_path.glob("*.json"))
    assert len(snapshots) >= 1
    data = json.loads(snapshots[0].read_text())
    assert "chunks_seen" in data
    assert "started_at" in data
    assert "finished_at" in data


async def test_dry_run_does_not_write_or_snapshot(seeded_engine, tmp_path):
    repo = FakeRepo()
    report = await build_graph(
        engine=seeded_engine, repo=repo, dry_run=True, snapshot_dir=tmp_path,
    )
    assert repo.entities_upserted == []
    assert repo.chunks_upserted == []
    assert list(tmp_path.glob("*.json")) == []
    # report still tallies (counts what WOULD be written)
    assert report.chunks_seen == 3


async def test_report_includes_per_label_counts(seeded_engine, tmp_path):
    repo = FakeRepo()
    report = await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)
    # populated by stats_by_label() call inside build_graph
    assert "Chunk" in report.nodes_by_label
    assert report.nodes_by_label["Chunk"] >= 3


async def test_report_includes_edges_by_type(seeded_engine, tmp_path):
    repo = FakeRepo()
    report = await build_graph(engine=seeded_engine, repo=repo, snapshot_dir=tmp_path)
    assert "MENTIONED_IN" in report.edges_by_type
    assert "INDICATED_FOR" in report.edges_by_type
