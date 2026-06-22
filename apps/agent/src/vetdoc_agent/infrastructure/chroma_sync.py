"""Phase 4 Sprint 3 — Chroma payload sync helpers.

When ``chunks.deprecated_at`` changes in Postgres (via conflict resolve or
admin action), the corresponding Chroma payload must mirror the change
so that ``build_where_filter`` can exclude the chunk from retrieval. We
use a boolean ``is_deprecated`` flag (NOT the timestamp directly) because
Chroma's metadata filter doesn't accept ``$eq: None`` reliably across
versions — see Phase 3 §11 discovery on the same gotcha.

Two helpers:
  * ``sync_deprecated_chunks_to_chroma(coll, ids, deprecated_at)`` —
    mark each chunk's payload ``is_deprecated=True`` + write timestamp.
  * ``sync_undeprecate_chunks_to_chroma(coll, ids)`` — reverse path for
    curator override / Phase 4.5 unarchive.

Chunks that aren't in Chroma yet (Phase 1 push hadn't reached them) are
counted as ``missing`` and skipped — not a hard error; the bulk
reconciler script picks them up later.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-7.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 3 step 6-7.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

logger = logging.getLogger(__name__)


@dataclass
class SyncReport:
    """Counts for caller — number of payloads updated vs. missing in Chroma."""
    updated: int = 0
    missing: int = 0


class _CollectionLike(Protocol):
    """Structural type covering chromadb.Collection's get + update."""

    def get(self, ids: list[str]) -> dict[str, Any]: ...
    def update(self, ids: list[str], metadatas: list[dict[str, Any]]) -> None: ...


def _existing_payloads(collection: _CollectionLike, ids: list[str]) -> dict[str, dict[str, Any]]:
    """Pull current payloads keyed by id for the supplied list.

    Chroma's `get` returns parallel lists; we zip them back into a dict.
    """
    if not ids:
        return {}
    resp = collection.get(ids=ids)
    found_ids = resp.get("ids") or []
    metas = resp.get("metadatas") or []
    return {i: (m or {}) for i, m in zip(found_ids, metas)}


def sync_deprecated_chunks_to_chroma(
    collection: _CollectionLike,
    chunk_ids: list[str],
    *,
    deprecated_at: datetime,
) -> SyncReport:
    """Set ``is_deprecated=True`` + ``deprecated_at`` on each payload.

    Existing metadata fields (validation_status, species_csv, language,
    etc.) are preserved — the helper merges into the current payload
    rather than replacing it.

    Batches into a SINGLE ``collection.update`` call for the matched
    subset — Chroma is much faster on bulk updates than N single calls.
    """
    report = SyncReport()
    if not chunk_ids:
        return report
    iso_ts = deprecated_at.isoformat()
    existing = _existing_payloads(collection, list(chunk_ids))
    matched_ids: list[str] = []
    matched_metas: list[dict[str, Any]] = []
    for chunk_id in chunk_ids:
        payload = existing.get(chunk_id)
        if payload is None:
            report.missing += 1
            continue
        # Merge into the existing payload (don't replace it).
        new_meta = {**payload, "is_deprecated": True, "deprecated_at": iso_ts}
        matched_ids.append(chunk_id)
        matched_metas.append(new_meta)
    if matched_ids:
        collection.update(ids=matched_ids, metadatas=matched_metas)
        report.updated = len(matched_ids)
    logger.info(
        "sync_deprecated_chunks_to_chroma: updated=%d missing=%d (total in=%d)",
        report.updated, report.missing, len(chunk_ids),
    )
    return report


def sync_undeprecate_chunks_to_chroma(
    collection: _CollectionLike,
    chunk_ids: list[str],
) -> SyncReport:
    """Clear ``is_deprecated`` flag + ``deprecated_at`` on each payload.

    Used by curator override (post-mortem revert of an archive decision)
    and by Phase 4.5 historical-query intent (re-include for one-off
    queries — though Phase 4.5 will use a different retrieval path, not
    this helper).

    Chroma payloads don't accept None scalars reliably; we use empty
    string as the cleared sentinel for ``deprecated_at`` (matching the
    pattern used in Phase 2 for cleared fields).
    """
    report = SyncReport()
    if not chunk_ids:
        return report
    existing = _existing_payloads(collection, list(chunk_ids))
    matched_ids: list[str] = []
    matched_metas: list[dict[str, Any]] = []
    for chunk_id in chunk_ids:
        payload = existing.get(chunk_id)
        if payload is None:
            report.missing += 1
            continue
        new_meta = {**payload, "is_deprecated": False, "deprecated_at": ""}
        matched_ids.append(chunk_id)
        matched_metas.append(new_meta)
    if matched_ids:
        collection.update(ids=matched_ids, metadatas=matched_metas)
        report.updated = len(matched_ids)
    logger.info(
        "sync_undeprecate_chunks_to_chroma: updated=%d missing=%d",
        report.updated, report.missing,
    )
    return report
