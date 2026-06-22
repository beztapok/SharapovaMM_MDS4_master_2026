"""Phase 3 Sprint 1 — Relations auto-tagger unit tests.

Covers the pure logic (prompt build, parse_extraction validation, cost
estimate) + orchestrator behavior (idempotency, cost guard, graceful
Bedrock failure). DB is sqlite + a hand-rolled table set so we don't
need a live Postgres.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, text as sql_text

from vetdoc_agent.application.auto_tag_relations import (
    CONDITION_ROLES,
    DRUG_CATEGORIES,
    DRUG_MENTIONED_AS,
    ENTITY_TYPES,
    RELATION_TYPES,
    AutoTagReport,
    auto_tag_relations,
    build_prompt,
    cost_from_tokens,
    estimate_cost,
    fetch_target_chunks,
    parse_extraction,
)


# ── build_prompt ─────────────────────────────────────────────────────────────


def test_prompt_includes_all_closed_set_lists():
    p = build_prompt("amoxicillin 10 mg/kg PO q12h", heading_path="Antibiotics", content_type="text")
    # every closed-set value MUST appear in prompt so the LLM can pick it
    for cat in DRUG_CATEGORIES:
        assert cat in p
    for rel in RELATION_TYPES:
        assert rel in p
    for role in CONDITION_ROLES:
        assert role in p
    for etype in ENTITY_TYPES:
        assert etype in p


def test_prompt_truncates_long_text_with_marker():
    long_text = "x" * 5000
    p = build_prompt(long_text)
    # body slice is capped at 1800 chars + truncation marker
    assert "…(truncated)" in p
    # the truncated chunk text section should be smaller than the full input
    assert "x" * 5000 not in p


def test_prompt_passes_existing_species_for_context():
    p = build_prompt("text", existing_species=["cat", "dog"])
    assert "(already tagged): cat, dog" in p


def test_prompt_passes_none_marker_when_no_species():
    p = build_prompt("text", existing_species=[])
    assert "(already tagged): (none)" in p


# ── parse_extraction — happy path ────────────────────────────────────────────


def test_parse_happy_path_keeps_valid_entries():
    raw = json.dumps({
        "drugs": [
            {"name_en": "amoxicillin", "name_uk": "амоксицилін",
             "category": "antibiotic", "mentioned_as": "indication"},
        ],
        "conditions": [
            {"name_en": "urinary tract infection", "name_uk": None,
             "icd_vet": None, "role": "indication"},
        ],
        "relations": [
            {"from_type": "drug", "from_value": "amoxicillin",
             "relation": "indicated_for", "to_type": "condition",
             "to_value": "urinary tract infection", "context": "first-line for UTI"},
        ],
    })
    cleaned, warnings = parse_extraction(raw)
    assert len(cleaned["drugs"]) == 1
    assert cleaned["drugs"][0]["name_en"] == "amoxicillin"
    assert cleaned["drugs"][0]["category"] == "antibiotic"
    assert len(cleaned["conditions"]) == 1
    assert len(cleaned["relations"]) == 1
    assert cleaned["relations"][0]["relation"] == "indicated_for"
    assert warnings == []


def test_parse_strips_markdown_fences():
    raw = '```json\n{"drugs": [], "conditions": [], "relations": []}\n```'
    cleaned, warnings = parse_extraction(raw)
    assert cleaned == {"drugs": [], "conditions": [], "relations": []}
    assert warnings == []


def test_parse_empty_arrays_are_valid_non_medical():
    raw = '{"drugs": [], "conditions": [], "relations": []}'
    cleaned, warnings = parse_extraction(raw)
    assert cleaned == {"drugs": [], "conditions": [], "relations": []}
    assert warnings == []  # empty != failure


def test_parse_empty_input_yields_empty_with_warning():
    cleaned, warnings = parse_extraction("")
    assert cleaned == {"drugs": [], "conditions": [], "relations": []}
    assert warnings and "empty response" in warnings[0]


def test_parse_invalid_json_yields_empty_with_warning():
    cleaned, warnings = parse_extraction("not json {{{")
    assert cleaned == {"drugs": [], "conditions": [], "relations": []}
    assert any("json decode failed" in w for w in warnings)


# ── parse_extraction — closed-set policy ─────────────────────────────────────


def test_parse_invalid_drug_category_downgrades_to_other():
    """Invalid category → downgrade (drug NOT dropped, becomes "other")."""
    raw = json.dumps({
        "drugs": [
            {"name_en": "metronidazole", "category": "bogus_category",
             "mentioned_as": "indication"},
        ],
        "conditions": [], "relations": [],
    })
    cleaned, warnings = parse_extraction(raw)
    assert len(cleaned["drugs"]) == 1
    # downgrade rule: invalid category becomes "other" so the DTO still validates
    assert cleaned["drugs"][0]["category"] == "other"
    assert any("downgrade to None" in w for w in warnings)


def test_parse_invalid_condition_role_downgrades_to_indication():
    raw = json.dumps({
        "drugs": [],
        "conditions": [{"name_en": "cystitis", "role": "made_up"}],
        "relations": [],
    })
    cleaned, warnings = parse_extraction(raw)
    assert len(cleaned["conditions"]) == 1
    assert cleaned["conditions"][0]["role"] == "indication"
    assert any("downgrade to 'indication'" in w for w in warnings)


def test_parse_invalid_relation_type_drops_edge():
    """Invalid relation type → DROP (closed enum is non-negotiable for graph)."""
    raw = json.dumps({
        "drugs": [], "conditions": [],
        "relations": [
            {"from_type": "drug", "from_value": "x",
             "relation": "kills_with_fire",
             "to_type": "condition", "to_value": "y", "context": ""},
        ],
    })
    cleaned, warnings = parse_extraction(raw)
    assert cleaned["relations"] == []
    assert any("relation invalid type" in w and "drop" in w for w in warnings)


def test_parse_invalid_entity_type_drops_edge():
    raw = json.dumps({
        "drugs": [], "conditions": [],
        "relations": [
            {"from_type": "topic", "from_value": "x",  # topic NOT in ENTITY_TYPES
             "relation": "indicated_for",
             "to_type": "drug", "to_value": "y"},
        ],
    })
    cleaned, warnings = parse_extraction(raw)
    assert cleaned["relations"] == []
    assert any("invalid from_type" in w for w in warnings)


def test_parse_missing_required_fields_drops_entry():
    """name_en missing → drop drug; missing endpoint values → drop relation."""
    raw = json.dumps({
        "drugs": [{"name_en": "", "category": "antibiotic", "mentioned_as": "indication"}],
        "conditions": [{"role": "indication"}],
        "relations": [
            {"from_type": "drug", "from_value": "",
             "relation": "indicated_for", "to_type": "condition", "to_value": "y"},
        ],
    })
    cleaned, warnings = parse_extraction(raw)
    assert cleaned["drugs"] == []
    assert cleaned["conditions"] == []
    assert cleaned["relations"] == []


def test_parse_invalid_drug_mentioned_as_defaults_to_indication():
    raw = json.dumps({
        "drugs": [
            {"name_en": "ivermectin", "category": "antiparasitic",
             "mentioned_as": "unknown_role"},
        ],
        "conditions": [], "relations": [],
    })
    cleaned, warnings = parse_extraction(raw)
    assert len(cleaned["drugs"]) == 1
    assert cleaned["drugs"][0]["mentioned_as"] == "indication"
    assert any("invalid mentioned_as" in w for w in warnings)


def test_parse_non_dict_top_level_yields_empty():
    cleaned, warnings = parse_extraction("[1, 2, 3]")
    assert cleaned == {"drugs": [], "conditions": [], "relations": []}
    assert any("top-level not a JSON object" in w for w in warnings)


# ── estimate_cost / cost_from_tokens ────────────────────────────────────────


def test_estimate_cost_zero_chunks_zero_dollars():
    assert estimate_cost(0) == 0.0


def test_estimate_cost_370_chunks_under_2_dollars():
    """Sanity bounds: 370-chunk pass projects to ~$0.85 at default token rates."""
    cost = estimate_cost(370)
    assert 0.5 < cost < 2.0


def test_cost_from_tokens_monotonic():
    assert cost_from_tokens(0, 0) == 0.0
    a = cost_from_tokens(1000, 1000)
    b = cost_from_tokens(10_000, 10_000)
    assert b > a


# ── DB fixture (sqlite) for orchestrator tests ──────────────────────────────


@pytest.fixture
def db_engine(tmp_path):
    """SQLite engine with chunks + chunk_metadata schema mimicking Postgres.

    sqlite has JSON1 since 3.9; jsonb_array_length is faked via the SQL we
    write — we craft queries that work on both. For these tests we use
    sqlite's `json_array_length(x)` via attached function.
    """
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    with engine.begin() as conn:
        conn.execute(sql_text("""
            CREATE TABLE chunks (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                "index" INTEGER NOT NULL,
                text TEXT NOT NULL,
                content_type TEXT NOT NULL,
                heading_path TEXT NOT NULL,
                validation_status TEXT NOT NULL
            )
        """))
        conn.execute(sql_text("""
            CREATE TABLE chunk_metadata (
                chunk_id TEXT PRIMARY KEY,
                species TEXT NOT NULL DEFAULT '[]',
                drugs TEXT NOT NULL DEFAULT '[]',
                conditions TEXT NOT NULL DEFAULT '[]',
                relations TEXT NOT NULL DEFAULT '[]'
            )
        """))
    yield engine
    engine.dispose()


def _seed_chunk(engine, chunk_id, doc_id, idx, text, *, relations="[]", species="[]", status="approved"):
    with engine.begin() as conn:
        conn.execute(sql_text("""
            INSERT INTO chunks (id, document_id, "index", text, content_type, heading_path, validation_status)
            VALUES (:id, :doc, :idx, :text, 'text', '[]', :status)
        """), {"id": chunk_id, "doc": doc_id, "idx": idx, "text": text, "status": status})
        conn.execute(sql_text("""
            INSERT INTO chunk_metadata (chunk_id, species, drugs, conditions, relations)
            VALUES (:id, :sp, '[]', '[]', :rel)
        """), {"id": chunk_id, "sp": species, "rel": relations})


# fetch_target_chunks uses jsonb_array_length / jsonb_array_elements_text —
# sqlite doesn't speak that. For orchestrator integration we monkey-patch
# fetch_target_chunks instead of running the real SQL.


def test_idempotency_skips_already_tagged_when_force_false(monkeypatch, db_engine):
    """If a chunk has non-empty relations, default run skips it; --force overrides."""
    # Override the fetch function so we don't fight sqlite's JSON syntax.
    seen_calls = []

    def fake_fetch(engine, *, document_id=None, force=False, limit=None):
        seen_calls.append({"force": force, "limit": limit})
        if not force:
            return []  # already-tagged filtered out
        return [{
            "chunk_id": "c1", "text": "amox",
            "content_type": "text", "heading_path": "",
            "species": "[]", "relations_len": 1,
        }]

    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.fetch_target_chunks",
        fake_fetch,
    )
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.count_already_tagged",
        lambda engine, document_id=None: 5,
    )

    bedrock = MagicMock()
    report = auto_tag_relations(
        engine=db_engine, bedrock_client=bedrock, dry_run=True, force=False,
    )
    assert seen_calls[0]["force"] is False
    assert report.chunks_seen == 0
    assert report.chunks_already_tagged == 5

    # Now with --force
    report2 = auto_tag_relations(
        engine=db_engine, bedrock_client=bedrock, dry_run=True, force=True,
    )
    assert seen_calls[-1]["force"] is True
    assert report2.chunks_seen == 1


def test_cost_guard_raises_when_projected_above_cap(monkeypatch, db_engine):
    """Hard cap fail-fast — never invoke Bedrock if estimate > cap."""
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.fetch_target_chunks",
        lambda *a, **kw: [{"chunk_id": f"c{i}", "text": "t", "content_type": "text",
                           "heading_path": "", "species": "[]", "relations_len": 0}
                          for i in range(10000)],
    )
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.count_already_tagged",
        lambda *a, **kw: 0,
    )

    bedrock = MagicMock()
    with pytest.raises(RuntimeError, match="exceeds cap"):
        auto_tag_relations(
            engine=db_engine, bedrock_client=bedrock,
            dry_run=True, max_cost_usd=0.01,
        )
    bedrock.converse.assert_not_called()


def test_orchestrator_handles_bedrock_failure_gracefully(monkeypatch, db_engine):
    """Per-chunk Bedrock exception → counted in chunks_errored, batch continues."""
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.fetch_target_chunks",
        lambda *a, **kw: [
            {"chunk_id": "c1", "text": "t1", "content_type": "text", "heading_path": "",
             "species": "[]", "relations_len": 0},
            {"chunk_id": "c2", "text": "t2", "content_type": "text", "heading_path": "",
             "species": "[]", "relations_len": 0},
        ],
    )
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.count_already_tagged",
        lambda *a, **kw: 0,
    )

    persisted = []
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.persist_extraction",
        lambda eng, cid, ex: persisted.append((cid, ex)),
    )

    bedrock = MagicMock()
    # c1 fails, c2 succeeds with empty arrays (non-medical)
    bedrock.converse.side_effect = [
        Exception("Bedrock 5xx"),
        {
            "output": {"message": {"content": [
                {"text": '{"drugs": [], "conditions": [], "relations": []}'}
            ]}},
            "usage": {"inputTokens": 100, "outputTokens": 30},
        },
    ]

    report = auto_tag_relations(
        engine=db_engine, bedrock_client=bedrock, max_cost_usd=10.0,
    )
    assert report.chunks_seen == 2
    assert report.chunks_errored == 1
    assert report.chunks_processed == 1
    # c2 returned all-empty → non-medical bucket
    assert report.chunks_skipped_non_medical == 1
    # persist_extraction NOT called for c2 (all-empty short-circuits write)
    assert persisted == []


def test_orchestrator_persists_only_non_empty_extractions(monkeypatch, db_engine):
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.fetch_target_chunks",
        lambda *a, **kw: [
            {"chunk_id": "c1", "text": "amox", "content_type": "text", "heading_path": "",
             "species": "[]", "relations_len": 0},
        ],
    )
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.count_already_tagged",
        lambda *a, **kw: 0,
    )

    persisted: list = []
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.persist_extraction",
        lambda eng, cid, ex: persisted.append((cid, ex)),
    )

    bedrock = MagicMock()
    bedrock.converse.return_value = {
        "output": {"message": {"content": [{"text": json.dumps({
            "drugs": [{"name_en": "amoxicillin", "category": "antibiotic",
                       "mentioned_as": "indication"}],
            "conditions": [],
            "relations": [],
        })}]}},
        "usage": {"inputTokens": 200, "outputTokens": 50},
    }

    report = auto_tag_relations(engine=db_engine, bedrock_client=bedrock, max_cost_usd=10.0)
    assert report.chunks_processed == 1
    assert report.chunks_skipped_non_medical == 0  # had drugs → persisted
    assert report.drugs_total == 1
    assert len(persisted) == 1
    assert persisted[0][0] == "c1"
    assert persisted[0][1]["drugs"][0]["name_en"] == "amoxicillin"


def test_report_as_dict_has_all_keys():
    r = AutoTagReport()
    d = r.as_dict()
    expected_keys = {
        "chunks_seen", "chunks_processed", "chunks_already_tagged",
        "chunks_skipped_non_medical", "chunks_errored",
        "drugs_total", "conditions_total", "relations_total",
        "relations_dropped", "drugs_category_downgraded",
        "conditions_role_downgraded",
        "in_tokens", "out_tokens", "cost_usd",
        "estimated_cost_usd", "coverage_percent", "warnings_count",
    }
    assert set(d.keys()) == expected_keys


def test_dry_run_does_not_invoke_bedrock(monkeypatch, db_engine):
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.fetch_target_chunks",
        lambda *a, **kw: [
            {"chunk_id": "c1", "text": "t", "content_type": "text", "heading_path": "",
             "species": "[]", "relations_len": 0},
        ],
    )
    monkeypatch.setattr(
        "vetdoc_agent.application.auto_tag_relations.count_already_tagged",
        lambda *a, **kw: 0,
    )
    bedrock = MagicMock()
    report = auto_tag_relations(
        engine=db_engine, bedrock_client=bedrock, dry_run=True, max_cost_usd=10.0,
    )
    bedrock.converse.assert_not_called()
    assert report.chunks_seen == 1
    assert report.chunks_processed == 0  # dry run doesn't process


def test_decode_species_handles_jsonb_variants():
    from vetdoc_agent.application.auto_tag_relations import _decode_species
    assert _decode_species(None) == []
    assert _decode_species([]) == []
    assert _decode_species(["cat", "dog"]) == ["cat", "dog"]
    assert _decode_species('["cat"]') == ["cat"]
    assert _decode_species("not json") == []
    assert _decode_species({"unexpected": True}) == []


# Closed-set list parity — must match what taxonomy exports (regression guard
# against silent drift where taxonomy gains a relation type but prompt doesn't).
def test_drug_categories_match_taxonomy():
    from vetdoc.domain.taxonomy import DRUG_CATEGORIES as TAXONOMY_DRUGS

    assert list(DRUG_CATEGORIES) == list(TAXONOMY_DRUGS)


def test_relation_types_match_taxonomy():
    from vetdoc.domain.taxonomy import RELATION_TYPES as TAXONOMY_RELATIONS

    assert list(RELATION_TYPES) == list(TAXONOMY_RELATIONS)


# DRUG_MENTIONED_AS and CONDITION_ROLES are NOT in taxonomy.py — they live in
# chunk_metadata.py as Literal types. Verify parity against the source.
def test_drug_mentioned_as_matches_dto_literal():
    from vetdoc.domain.chunk_metadata import DrugMentionedAs

    # Literal[...] __args__ for a typing.Literal — works on 3.12.
    assert set(DRUG_MENTIONED_AS) == set(DrugMentionedAs.__args__)  # type: ignore[attr-defined]


def test_condition_roles_match_dto_literal():
    from vetdoc.domain.chunk_metadata import ConditionRole

    assert set(CONDITION_ROLES) == set(ConditionRole.__args__)  # type: ignore[attr-defined]
