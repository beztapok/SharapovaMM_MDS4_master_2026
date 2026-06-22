"""Sprint 1: hierarchy-aware re-rank — child chunks pull their master.

The function under test (`pull_masters_for_children`) talks to Postgres
and Chroma. We mock both to keep the test fast + deterministic.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from vetdoc_agent.core.retriever import (
    CHILD_CONTENT_TYPES,
    RetrievedChunk,
    pull_masters_for_children,
)


def _child(id_: str, content_type: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=id_,
        document=f"child-{id_}",
        metadata={"content_type": content_type},
        distance=0.2,
    )


def _other(id_: str, content_type: str = "text") -> RetrievedChunk:
    """Non-structured chunk (no parent — should be skipped by re-rank)."""
    return RetrievedChunk(
        chunk_id=id_,
        document=f"text-{id_}",
        metadata={"content_type": content_type},
        distance=0.3,
    )


@pytest.fixture
def all_child_types_covered():
    """Sanity: the CHILD_CONTENT_TYPES set covers every structured kind
    Phase 1 emits. If a new kind is added in Phase 1 and not here, hierarchy
    pull-up silently drops it — this test forces the diff to surface."""
    expected = {
        "structured_decision_tree_outcome",
        "structured_procedure_step",
        "structured_matrix_cell",
        "structured_dosing_modifier",
        "structured_differential_diagnosis",
        "structured_correlation_effect",
        "structured_life_cycle_stage",
        "structured_life_cycle_transition",
        "structured_life_cycle_zoonotic",
        "structured_geographic_distribution_area",
        "structured_geographic_distribution_variant",
    }
    return expected


def test_child_content_types_covers_every_phase1_kind(all_child_types_covered):
    assert CHILD_CONTENT_TYPES == all_child_types_covered


@pytest.mark.asyncio
async def test_no_children_means_no_lookup():
    """Pure text chunks → no Postgres / Chroma queries, identity return."""
    session = AsyncMock()
    chunks = [_other("t1"), _other("t2")]
    result = await pull_masters_for_children(session, chunks)
    assert result == chunks
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_child_pulls_master_via_postgres_then_chroma():
    """child chunk c1 → Postgres returns parent=m1 → Chroma get(m1) →
    master appended."""
    session = AsyncMock()
    # SQL returns list of (child_id, parent_id) tuples
    sql_result = MagicMock()
    sql_result.all.return_value = [("c1", "m1")]
    session.execute.return_value = sql_result

    fake_collection = MagicMock()
    fake_collection.get.return_value = {
        "ids": ["m1"],
        "documents": ["master document text"],
        "metadatas": [{"content_type": "structured_geographic_distribution_master",
                       "page_start": 14}],
    }

    chunks = [_child("c1", "structured_geographic_distribution_area")]
    with patch("vetdoc_agent.core.retriever.get_chroma_collection",
               return_value=fake_collection):
        result = await pull_masters_for_children(session, chunks)

    assert len(result) == 2
    assert result[0].chunk_id == "c1"
    assert result[1].chunk_id == "m1"
    assert result[1].pulled_as_master is True
    assert result[1].triggered_by_child == "c1"


@pytest.mark.asyncio
async def test_master_already_in_topk_is_not_duplicated():
    """MMR may have picked both the child AND its master. Don't add the
    master a second time."""
    session = AsyncMock()
    sql_result = MagicMock()
    sql_result.all.return_value = [("c1", "m1")]
    session.execute.return_value = sql_result

    fake_collection = MagicMock()
    fake_collection.get.return_value = {"ids": [], "documents": [], "metadatas": []}

    chunks = [
        _child("c1", "structured_geographic_distribution_area"),
        RetrievedChunk(chunk_id="m1", document="master already here",
                       metadata={"content_type": "structured_geographic_distribution_master"},
                       distance=0.25),
    ]
    with patch("vetdoc_agent.core.retriever.get_chroma_collection",
               return_value=fake_collection):
        result = await pull_masters_for_children(session, chunks)

    # No new chunk appended; the parent was already in the input.
    assert len(result) == 2
    # Chroma.get must NOT have been called at all — parents_to_fetch was
    # empty (master m1 already in `chunks`), so we short-circuit before
    # the Chroma round-trip.
    fake_collection.get.assert_not_called()


@pytest.mark.asyncio
async def test_multiple_children_sharing_one_master():
    """Two siblings → one Postgres query → one Chroma get → one master appended."""
    session = AsyncMock()
    sql_result = MagicMock()
    sql_result.all.return_value = [("c1", "m1"), ("c2", "m1")]
    session.execute.return_value = sql_result

    fake_collection = MagicMock()
    fake_collection.get.return_value = {
        "ids": ["m1"],
        "documents": ["master narrative"],
        "metadatas": [{"content_type": "structured_decision_tree_master"}],
    }

    chunks = [
        _child("c1", "structured_decision_tree_outcome"),
        _child("c2", "structured_decision_tree_outcome"),
    ]
    with patch("vetdoc_agent.core.retriever.get_chroma_collection",
               return_value=fake_collection):
        result = await pull_masters_for_children(session, chunks)

    # 2 children + 1 deduplicated master
    assert len(result) == 3
    master_count = sum(1 for c in result if c.pulled_as_master)
    assert master_count == 1


@pytest.mark.asyncio
async def test_child_with_null_parent_skipped():
    """SQL filter `parent_chunk_id IS NOT NULL` guarantees these don't
    surface, but the function must also tolerate empty SQL result."""
    session = AsyncMock()
    sql_result = MagicMock()
    sql_result.all.return_value = []  # no parents found
    session.execute.return_value = sql_result

    chunks = [_child("c1", "structured_matrix_cell")]
    result = await pull_masters_for_children(session, chunks)
    assert result == chunks
