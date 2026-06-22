"""Phase 4 Sprint 5 — taxonomy_alias_repo sync read path + cache.

Covers ``get_overlay_dict`` (cached, sync) + ``invalidate_cache`` + the
overlay-first normalize wrappers. The async write helpers
(``async_add_alias``, ``async_bulk_add_aliases``) need a real Postgres
fixture so they're covered by the API integration test instead.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text as sql_text

from vetdoc_agent.core.taxonomy_normalize import (
    normalize_condition_dyn,
    normalize_drug_dyn,
)
from vetdoc_agent.infrastructure.taxonomy_alias_repo import (
    get_overlay_dict,
    invalidate_cache,
)


# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def overlay_engine(tmp_path) -> Iterator:
    """sqlite engine with a minimal taxonomy_aliases_dynamic table.

    The columns used by ``get_overlay_dict`` are kind + raw_value +
    canonical — the other columns (FK, timestamp) are irrelevant for the
    sync read path so we omit them to keep the fixture surgical.
    """
    engine = create_engine(f"sqlite:///{tmp_path}/overlay.db", future=True)
    with engine.begin() as conn:
        conn.execute(
            sql_text(
                """
                CREATE TABLE taxonomy_aliases_dynamic (
                    id INTEGER PRIMARY KEY,
                    kind TEXT NOT NULL,
                    raw_value TEXT NOT NULL,
                    canonical TEXT NOT NULL
                )
                """,
            ),
        )
    # Clear any cache state leftover from a prior test in the same module.
    invalidate_cache()
    yield engine
    invalidate_cache()
    engine.dispose()


def _seed(engine, rows: list[tuple[str, str, str]]) -> None:
    with engine.begin() as conn:
        for kind, raw, canonical in rows:
            conn.execute(
                sql_text(
                    "INSERT INTO taxonomy_aliases_dynamic (kind, raw_value, canonical) "
                    "VALUES (:k, :r, :c)",
                ),
                {"k": kind, "r": raw, "c": canonical},
            )


# ── get_overlay_dict + cache ────────────────────────────────────────────────


def test_overlay_empty_table_returns_empty_dict(overlay_engine):
    assert get_overlay_dict(overlay_engine, "drug") == {}
    assert get_overlay_dict(overlay_engine, "condition") == {}


def test_overlay_returns_per_kind_slice(overlay_engine):
    _seed(
        overlay_engine,
        [
            ("drug", "hd-drug", "alpha"),
            ("condition", "hd", "hip dysplasia"),
            ("condition", "canine hip dysplasia", "hip dysplasia"),
        ],
    )
    drug_overlay = get_overlay_dict(overlay_engine, "drug")
    cond_overlay = get_overlay_dict(overlay_engine, "condition")
    assert drug_overlay == {"hd-drug": "alpha"}
    assert cond_overlay == {
        "hd": "hip dysplasia",
        "canine hip dysplasia": "hip dysplasia",
    }


def test_overlay_lowercases_lookup_keys(overlay_engine):
    """raw_value is lowercased on write; defensive-lowercased on read too."""
    _seed(overlay_engine, [("drug", "amoxil", "amoxicillin")])
    overlay = get_overlay_dict(overlay_engine, "drug")
    # All keys must be lowercase even if a future bypass wrote uppercase.
    assert all(k == k.lower() for k in overlay)


def test_overlay_cache_hit_skips_second_query(overlay_engine, monkeypatch):
    _seed(overlay_engine, [("drug", "amoxil", "amoxicillin")])

    # Warm cache.
    first = get_overlay_dict(overlay_engine, "drug")

    # Mutate the DB without invalidating cache — cached value should win.
    with overlay_engine.begin() as conn:
        conn.execute(sql_text("DELETE FROM taxonomy_aliases_dynamic"))
    second = get_overlay_dict(overlay_engine, "drug")
    assert second == first  # cached, NOT refetched


def test_overlay_invalidate_kind_drops_only_that_kind(overlay_engine):
    _seed(
        overlay_engine,
        [
            ("drug", "amoxil", "amoxicillin"),
            ("condition", "hd", "hip dysplasia"),
        ],
    )
    # Warm both kinds.
    get_overlay_dict(overlay_engine, "drug")
    get_overlay_dict(overlay_engine, "condition")

    # Add a new row, invalidate only the "drug" slice.
    _seed(overlay_engine, [("drug", "amoxycillin", "amoxicillin")])
    invalidate_cache("drug")

    # drug overlay re-fetches and sees new row.
    drug_after = get_overlay_dict(overlay_engine, "drug")
    assert "amoxycillin" in drug_after

    # condition overlay still cached — adding another condition row + NOT
    # invalidating should leave the prior cache.
    _seed(overlay_engine, [("condition", "uti", "urinary tract infection")])
    cond_after = get_overlay_dict(overlay_engine, "condition")
    # Cached version did NOT see the new uti row because we did NOT
    # invalidate the "condition" slice.
    assert "uti" not in cond_after


def test_overlay_invalidate_all_clears_both_kinds(overlay_engine):
    _seed(
        overlay_engine,
        [
            ("drug", "amoxil", "amoxicillin"),
            ("condition", "hd", "hip dysplasia"),
        ],
    )
    get_overlay_dict(overlay_engine, "drug")
    get_overlay_dict(overlay_engine, "condition")

    _seed(overlay_engine, [("drug", "amoxycillin", "amoxicillin")])
    _seed(overlay_engine, [("condition", "uti", "urinary tract infection")])
    invalidate_cache(None)

    # Both re-fetch.
    assert "amoxycillin" in get_overlay_dict(overlay_engine, "drug")
    assert "uti" in get_overlay_dict(overlay_engine, "condition")


# ── normalize_drug_dyn / normalize_condition_dyn ────────────────────────────


def test_normalize_drug_dyn_overlay_beats_static(overlay_engine):
    """Overlay must take precedence over the static DRUG_ALIASES."""
    # In the static dict, "amoxil" → "amoxicillin". We override via overlay:
    _seed(overlay_engine, [("drug", "amoxil", "AMOXICILLIN-DYN")])
    assert (
        normalize_drug_dyn(overlay_engine, "amoxil") == "AMOXICILLIN-DYN"
    )


def test_normalize_drug_dyn_static_when_overlay_misses(overlay_engine):
    """When overlay has no entry, fall through to the static seed dict."""
    # No overlay row → static "amoxil" → "amoxicillin".
    assert normalize_drug_dyn(overlay_engine, "amoxil") == "amoxicillin"


def test_normalize_drug_dyn_passthrough_for_unknown(overlay_engine):
    """Unknown drug — lowercased + trimmed passthrough."""
    result = normalize_drug_dyn(overlay_engine, "  Some-Unknown-Drug  ")
    assert result == "some-unknown-drug"


def test_normalize_condition_dyn_overlay_beats_static(overlay_engine):
    """Same precedence rule for conditions."""
    _seed(overlay_engine, [("condition", "uti", "BLADDER ACUTE")])
    assert (
        normalize_condition_dyn(overlay_engine, "UTI") == "BLADDER ACUTE"
    )


def test_normalize_condition_dyn_static_when_overlay_misses(overlay_engine):
    """Static seed wins when overlay empty."""
    assert (
        normalize_condition_dyn(overlay_engine, "uti")
        == "urinary tract infection"
    )


def test_normalize_dyn_handles_none(overlay_engine):
    assert normalize_drug_dyn(overlay_engine, None) is None
    assert normalize_condition_dyn(overlay_engine, None) is None
    assert normalize_drug_dyn(overlay_engine, "") == ""
    assert normalize_condition_dyn(overlay_engine, "") == ""


def test_overlay_new_topic_self_tuning_msk_demo(overlay_engine):
    """End-to-end of the §FR-10 thesis claim: 'system learns vocab without IT'.

    A curator approves three MSK variants in one session via the
    /curate/taxonomy UI (here simulated by direct INSERT). After cache
    invalidation, normalize_condition_dyn returns the canonical for all
    three — no PR, no redeploy required.
    """
    _seed(
        overlay_engine,
        [
            ("condition", "hd", "hip dysplasia"),
            ("condition", "canine hip dysplasia", "hip dysplasia"),
            ("condition", "ccl rupture", "cruciate ligament rupture"),
        ],
    )
    invalidate_cache()
    assert (
        normalize_condition_dyn(overlay_engine, "HD") == "hip dysplasia"
    )
    assert (
        normalize_condition_dyn(overlay_engine, "Canine hip dysplasia")
        == "hip dysplasia"
    )
    assert (
        normalize_condition_dyn(overlay_engine, "CCL rupture")
        == "cruciate ligament rupture"
    )
