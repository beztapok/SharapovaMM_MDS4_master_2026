"""Phase 4 Sprint 5 — taxonomy alias repository (overlay over static dict).

Two-tier API for the same table:

* **Sync read path** (``get_overlay_dict``) — used by hot-path normalize
  helpers in ``application/build_graph.py`` and
  ``application/auto_tag_relations.py``. Module-level 60s TTL cache keeps
  per-row latency at ~0 after warm-up. The cache is per-kind, so a write
  to one kind invalidates only that slice.

* **Async write path** (``async_*`` helpers) — used by the API endpoints
  in ``api/taxonomy_suggestions.py``. After a successful commit, callers
  MUST invoke ``invalidate_cache(kind)`` so the next normalize sees the
  new alias without waiting for the TTL to expire.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §3.2 + §4.2b.
"""

from __future__ import annotations

import threading
import time
from typing import Literal
from uuid import UUID

from sqlalchemy import Engine, select, text as sql_text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc.infrastructure.db.models import TaxonomyAliasDynORM

Kind = Literal["drug", "condition"]

_CACHE_TTL_SECONDS: float = 60.0

# Module-level cache: { kind -> (loaded_at_ts, {raw_lower: canonical}) }.
# Guarded by _cache_lock — concurrent reads OK, concurrent writes need the
# lock so we don't double-fetch.
_cache: dict[str, tuple[float, dict[str, str]]] = {}
_cache_lock = threading.RLock()


def invalidate_cache(kind: Kind | None = None) -> None:
    """Drop cached overlay for one kind (or both when ``kind=None``).

    Call after every successful insert/update/delete on the overlay table
    so reads see the change without waiting for the TTL.
    """
    with _cache_lock:
        if kind is None:
            _cache.clear()
        else:
            _cache.pop(kind, None)


def _fetch_overlay_dict_sync(engine: Engine, kind: Kind) -> dict[str, str]:
    """One SQL round-trip — pull all rows for ``kind`` and shape into dict.

    Graceful when the overlay table doesn't exist (e.g. an older test
    fixture that predates Alembic 0012, or a pre-migration environment).
    Returns an empty dict — callers fall through to static normalize.
    """
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                sql_text(
                    "SELECT raw_value, canonical "
                    "FROM taxonomy_aliases_dynamic "
                    "WHERE kind = :kind"
                ),
                {"kind": kind},
            ).all()
    except OperationalError:
        # Table missing → no overlay applied; static dict still works.
        return {}
    # raw_value is lowercased on write, but defensive-lowercase on read too
    # in case a future code path bypasses the helper.
    return {row[0].lower(): row[1] for row in rows}


def get_overlay_dict(engine: Engine, kind: Kind) -> dict[str, str]:
    """Cached read of all overlay rows for one ``kind``.

    Hot path — called from build_graph + auto_tag_relations on every
    normalize call. The first call after a TTL window pays a single SQL
    query; subsequent calls inside 60s return the cached dict directly.
    """
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(kind)
        if cached is not None:
            loaded_at, payload = cached
            if now - loaded_at < _CACHE_TTL_SECONDS:
                return payload
        # Miss or stale — fetch under the lock to coalesce concurrent
        # callers (otherwise N threads might fetch in parallel).
        payload = _fetch_overlay_dict_sync(engine, kind)
        _cache[kind] = (now, payload)
        return payload


# ── Async write helpers (used by /api/agent/taxonomy-suggestions/*) ─────


async def async_add_alias(
    db: AsyncSession,
    *,
    kind: Kind,
    raw_value: str,
    canonical: str,
    created_by_suggestion_id: UUID | None = None,
    created_by: str = "localhost",
) -> TaxonomyAliasDynORM:
    """Insert OR upsert one alias row. Returns the persisted ORM.

    Dynamic > static precedence is enforced at the normalize layer, but
    runtime collisions (same (kind, raw_value) inserted twice) are
    deduplicated by the UNIQUE constraint. We use Postgres' ON CONFLICT
    DO UPDATE so the latest curator decision wins (canonical may change
    if a different suggestion approves the same raw_value with a
    different canonical).
    """
    raw_lower = raw_value.lower().strip()
    if not raw_lower:
        raise ValueError("raw_value cannot be empty after lower/strip")

    stmt = (
        pg_insert(TaxonomyAliasDynORM)
        .values(
            kind=kind,
            raw_value=raw_lower,
            canonical=canonical,
            created_by_suggestion_id=created_by_suggestion_id,
            created_by=created_by,
        )
        .on_conflict_do_update(
            constraint="uq_taxonomy_alias_dyn_per_kind",
            set_={
                "canonical": canonical,
                "created_by_suggestion_id": created_by_suggestion_id,
                "created_by": created_by,
            },
        )
        .returning(TaxonomyAliasDynORM)
    )
    row = (await db.execute(stmt)).scalar_one()
    return row


async def async_bulk_add_aliases(
    db: AsyncSession,
    *,
    kind: Kind,
    items: list[tuple[str, str]],
    created_by_suggestion_id: UUID | None = None,
    created_by: str = "localhost",
) -> int:
    """Insert N aliases in one statement. Returns inserted/updated count.

    Used by the approve endpoint: one cluster → N members → N aliases.
    """
    if not items:
        return 0
    rows: list[dict[str, str | UUID | None]] = []
    for raw_value, canonical in items:
        raw_lower = raw_value.lower().strip()
        if not raw_lower:
            continue
        rows.append(
            {
                "kind": kind,
                "raw_value": raw_lower,
                "canonical": canonical,
                "created_by_suggestion_id": created_by_suggestion_id,
                "created_by": created_by,
            },
        )
    if not rows:
        return 0
    stmt = (
        pg_insert(TaxonomyAliasDynORM)
        .values(rows)
        .on_conflict_do_update(
            constraint="uq_taxonomy_alias_dyn_per_kind",
            set_={
                "canonical": pg_insert(TaxonomyAliasDynORM).excluded.canonical,
                "created_by_suggestion_id": pg_insert(
                    TaxonomyAliasDynORM,
                ).excluded.created_by_suggestion_id,
                "created_by": pg_insert(TaxonomyAliasDynORM).excluded.created_by,
            },
        )
    )
    await db.execute(stmt)
    return len(rows)


async def async_list_aliases(
    db: AsyncSession, *, kind: Kind,
) -> list[TaxonomyAliasDynORM]:
    """Read all overlay rows for a kind — used by flatten script + diag."""
    stmt = (
        select(TaxonomyAliasDynORM)
        .where(TaxonomyAliasDynORM.kind == kind)
        .order_by(TaxonomyAliasDynORM.canonical, TaxonomyAliasDynORM.raw_value)
    )
    return list((await db.execute(stmt)).scalars().all())
