"""Phase 4 Sprint 1 — build_graph normalization tests.

Defence-in-depth: even if auto_tag_relations.py normalization is bypassed
(historical data, manual chunk_metadata edit, malformed LLM output that
survived parse_extraction), the graph build MUST still produce canonical
node names. This is the safety net per spec §FR-3.

Coverage:
  1. ``_entity_endpoint_key`` returns canonical for drug/condition.
  2. ``build_graph`` upserts canonical-named Drug/Condition nodes when
     chunk_metadata contains variants (e.g. "Amoxycillin", "UTI").
  3. Mentioned-in edges land on canonical keys.
  4. Relation edges between drug/condition endpoints carry canonical
     values on both sides.
  5. Unknown drug/condition values pass through (not dropped — Sprint 5
     mining will surface them as alias suggestions).

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-3.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 1 step 4-6.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, text as sql_text

from vetdoc_agent.application.build_graph import (
    _entity_endpoint_key,
    build_graph,
)


# Local FakeRepo (same shape as test_build_graph.FakeRepo — tests/ is not a
# package so we can't cross-import; duplicating ~30 lines is cleaner than
# adding an __init__.py and rewiring pytest collection).
class FakeRepo:
    def __init__(self):
        self.entities_upserted: list[tuple[str, str, dict]] = []
        self.chunks_upserted: list[dict] = []
        self.mentioned_in_edges: list[tuple[str, str, str, dict]] = []
        self.relation_edges: list[dict] = []
        self.cleared = False

    async def clear_all(self) -> None:
        self.cleared = True
        self.entities_upserted.clear()
        self.chunks_upserted.clear()
        self.mentioned_in_edges.clear()
        self.relation_edges.clear()

    async def upsert_entity(self, label, key, props):
        self.entities_upserted.append((label, key, props))
        return key

    async def upsert_chunk(self, props):
        self.chunks_upserted.append(props)
        return props["chunk_id"]

    async def upsert_mentioned_in(self, label, key, chunk_id, props):
        self.mentioned_in_edges.append((label, key, chunk_id, props))

    async def upsert_relation(
        self, *, from_label, from_key, relation, to_label, to_key,
        edge_props, source_doc_id, source_chunk_id,
    ):
        self.relation_edges.append({
            "from_label": from_label, "from_key": from_key,
            "relation": relation,
            "to_label": to_label, "to_key": to_key,
            "edge_props": edge_props,
            "source_doc_id": source_doc_id, "source_chunk_id": source_chunk_id,
        })

    async def stats_by_label(self):
        out: dict[str, int] = {}
        for label, _, _ in self.entities_upserted:
            out[label] = out.get(label, 0) + 1
        return out

    async def edges_by_type(self):
        out: dict[str, int] = {}
        for e in self.relation_edges:
            out[e["relation"]] = out.get(e["relation"], 0) + 1
        return out


# ── _entity_endpoint_key normalization ──────────────────────────────────────


class TestEntityEndpointKeyNormalizes:
    def test_drug_variant_returns_canonical(self):
        # British spelling → canonical via DRUG_ALIASES
        result = _entity_endpoint_key("drug", "Amoxycillin")
        assert result == ("Drug", "amoxicillin")

    def test_drug_brand_returns_generic(self):
        result = _entity_endpoint_key("drug", "Flagyl")
        assert result == ("Drug", "metronidazole")

    def test_condition_alias_returns_canonical(self):
        result = _entity_endpoint_key("condition", "UTI")
        assert result == ("Condition", "urinary tract infection")

    def test_condition_heartworm_returns_dirofilariasis(self):
        result = _entity_endpoint_key("condition", "heartworm")
        assert result == ("Condition", "dirofilariasis")

    def test_unknown_drug_passthrough_lowercased(self):
        result = _entity_endpoint_key("drug", "ZyrtecVet")
        assert result == ("Drug", "zyrtecvet")

    def test_unknown_condition_passthrough_lowercased(self):
        result = _entity_endpoint_key("condition", "Rare Tropical Disease")
        assert result == ("Condition", "rare tropical disease")

    def test_canonical_drug_remains_canonical(self):
        result = _entity_endpoint_key("drug", "amoxicillin")
        assert result == ("Drug", "amoxicillin")

    def test_drug_with_whitespace_normalized(self):
        result = _entity_endpoint_key("drug", "  Amoxycillin  ")
        assert result == ("Drug", "amoxicillin")

    def test_empty_drug_value_still_drops(self):
        assert _entity_endpoint_key("drug", "") is None
        assert _entity_endpoint_key("drug", "   ") is None


# ── End-to-end build_graph with variant chunk_metadata ──────────────────────


@pytest.fixture
def variant_engine(tmp_path):
    """sqlite with chunk_metadata containing drug/condition VARIANTS.

    Mirrors the post-Sprint-0 reality: an older book was ingested before
    Sprint 1, so chunk_metadata still contains "Amoxycillin", "Flagyl",
    "UTI" — variants. After Sprint 1 build_graph runs, the graph nodes
    must be canonical regardless.
    """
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

        conn.execute(sql_text("""
            INSERT INTO documents (id, title) VALUES ('doc-old', 'BSAVA 8th ed pre-normalize')
        """))

        # Three chunks each contributing VARIANT spellings of the same
        # drug/condition pair. Post-Sprint-1 build_graph must collapse
        # them into a single canonical pair of nodes.
        conn.execute(sql_text("""
            INSERT INTO chunks (id, document_id, "index", text, page_start, page_end, validation_status)
            VALUES ('c1', 'doc-old', 0, 'British spelling', 1, 1, 'approved'),
                   ('c2', 'doc-old', 1, 'Brand name',       2, 2, 'approved'),
                   ('c3', 'doc-old', 2, 'Generic',          3, 3, 'approved')
        """))
        conn.execute(sql_text("""
            INSERT INTO chunk_metadata (chunk_id, drugs, conditions, relations)
            VALUES
            ('c1',
                '[{"name_en":"Amoxycillin","category":"antibiotic","mentioned_as":"indication"}]',
                '[{"name_en":"UTI","role":"indication"}]',
                '[{"from_type":"drug","from_value":"Amoxycillin","relation":"indicated_for","to_type":"condition","to_value":"UTI"}]'
            ),
            ('c2',
                '[{"name_en":"Amoxil","category":"antibiotic","mentioned_as":"indication"}]',
                '[{"name_en":"cystitis","role":"indication"}]',
                '[{"from_type":"drug","from_value":"Amoxil","relation":"indicated_for","to_type":"condition","to_value":"cystitis"}]'
            ),
            ('c3',
                '[{"name_en":"amoxicillin","category":"antibiotic","mentioned_as":"indication"}]',
                '[{"name_en":"urinary tract infection","role":"indication"}]',
                '[{"from_type":"drug","from_value":"amoxicillin","relation":"indicated_for","to_type":"condition","to_value":"urinary tract infection"}]'
            )
        """))
    yield engine
    engine.dispose()


@pytest.mark.asyncio
async def test_variant_drug_names_collapse_to_one_canonical_drug_node(variant_engine, tmp_path):
    repo = FakeRepo()
    snap_dir = Path(tmp_path) / "snap"
    await build_graph(engine=variant_engine, repo=repo, snapshot_dir=snap_dir)

    # Every Drug upsert key should be canonical "amoxicillin", not a variant.
    drug_keys = {
        key for label, key, _ in repo.entities_upserted if label == "Drug"
    }
    assert drug_keys == {"amoxicillin"}, (
        f"Expected only canonical drug, got: {drug_keys}"
    )


@pytest.mark.asyncio
async def test_variant_condition_names_collapse_to_one_canonical_condition_node(
    variant_engine, tmp_path,
):
    repo = FakeRepo()
    snap_dir = Path(tmp_path) / "snap"
    await build_graph(engine=variant_engine, repo=repo, snapshot_dir=snap_dir)

    condition_keys = {
        key for label, key, _ in repo.entities_upserted if label == "Condition"
    }
    assert condition_keys == {"urinary tract infection"}, (
        f"Expected only canonical condition, got: {condition_keys}"
    )


@pytest.mark.asyncio
async def test_mentioned_in_edges_use_canonical_keys(variant_engine, tmp_path):
    repo = FakeRepo()
    snap_dir = Path(tmp_path) / "snap"
    await build_graph(engine=variant_engine, repo=repo, snapshot_dir=snap_dir)

    drug_edges = [
        (label, key) for label, key, _, _ in repo.mentioned_in_edges
        if label == "Drug"
    ]
    # All 3 chunks mention the drug → 3 mentioned_in edges; all keys canonical.
    assert len(drug_edges) == 3
    assert all(key == "amoxicillin" for _, key in drug_edges)


@pytest.mark.asyncio
async def test_relation_endpoints_use_canonical_keys_on_both_sides(
    variant_engine, tmp_path,
):
    repo = FakeRepo()
    snap_dir = Path(tmp_path) / "snap"
    await build_graph(engine=variant_engine, repo=repo, snapshot_dir=snap_dir)

    # All 3 chunks produced one indicated_for relation each → 3 edges total.
    rels = [e for e in repo.relation_edges if e["relation"] == "indicated_for"]
    assert len(rels) == 3
    # Every endpoint pair must be canonical.
    for e in rels:
        assert e["from_label"] == "Drug"
        assert e["from_key"] == "amoxicillin"
        assert e["to_label"] == "Condition"
        assert e["to_key"] == "urinary tract infection"


@pytest.mark.asyncio
async def test_multi_source_preservation_still_works_after_normalize(
    variant_engine, tmp_path,
):
    """Phase 3 invariant: multiple sources of same (from,type,to) → multiple edges.

    Even though all three chunks now collapse to one canonical pair, each
    chunk still produces its OWN edge (source_chunk_id differs). This is
    the foundation Phase 4 conflict detection builds on.
    """
    repo = FakeRepo()
    snap_dir = Path(tmp_path) / "snap"
    await build_graph(engine=variant_engine, repo=repo, snapshot_dir=snap_dir)

    rels = [e for e in repo.relation_edges if e["relation"] == "indicated_for"]
    assert len(rels) == 3, "Each source chunk must produce its own edge"
    chunk_ids = {e["source_chunk_id"] for e in rels}
    assert chunk_ids == {"c1", "c2", "c3"}
