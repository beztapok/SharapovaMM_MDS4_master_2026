"""Phase 4 Sprint 3 — chroma_sync tests.

Verifies that when a chunk receives ``deprecated_at`` in Postgres, the
mirror helper updates its Chroma payload with ``is_deprecated=True`` +
``deprecated_at=<iso>``. Used by both the resolve endpoint (per-chunk)
and the bulk reconciler script.

Tests mock the Chroma collection — no real Chroma client is touched.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-7.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 3 step 6-7.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from vetdoc_agent.infrastructure.chroma_sync import (
    sync_deprecated_chunks_to_chroma,
    sync_undeprecate_chunks_to_chroma,
)


# ── Fake collection capturing update calls ──────────────────────────────────


@dataclass
class _FakeCollection:
    """Mimics chromadb.Collection's get + update API."""
    existing_payloads: dict[str, dict]
    update_calls: list[dict] = field(default_factory=list)

    def get(self, ids):
        # Chroma returns a dict-of-lists shape; mimic minimally.
        matched_ids = [i for i in ids if i in self.existing_payloads]
        return {
            "ids": matched_ids,
            "metadatas": [self.existing_payloads[i] for i in matched_ids],
        }

    def update(self, ids, metadatas):
        self.update_calls.append({"ids": list(ids), "metadatas": list(metadatas)})
        for i, m in zip(ids, metadatas):
            # Mimic Chroma's PATCH-like behavior: merge into existing payload.
            base = self.existing_payloads.setdefault(i, {})
            base.update(m)


# ── deprecate-direction ─────────────────────────────────────────────────────


def test_sync_deprecated_marks_is_deprecated_true_and_writes_timestamp():
    chunk_a = str(uuid4())
    coll = _FakeCollection(existing_payloads={
        chunk_a: {"validation_status": "approved", "species_csv": "cat,dog"},
    })
    ts = datetime(2026, 5, 24, 10, 0, 0, tzinfo=timezone.utc)

    result = sync_deprecated_chunks_to_chroma(coll, [chunk_a], deprecated_at=ts)

    assert result.updated == 1
    assert result.missing == 0
    assert len(coll.update_calls) == 1
    meta = coll.update_calls[0]["metadatas"][0]
    assert meta["is_deprecated"] is True
    assert meta["deprecated_at"] == ts.isoformat()


def test_sync_deprecated_preserves_existing_payload_fields():
    """Spec: ``collection.update(metadatas=[{**existing, "is_deprecated": True}])``.
    Other payload fields (species_csv, language, etc.) must NOT be wiped."""
    chunk_a = str(uuid4())
    coll = _FakeCollection(existing_payloads={
        chunk_a: {
            "validation_status": "approved",
            "species_csv": "cat,dog",
            "language": "en",
            "page_start": 287,
        },
    })
    ts = datetime(2026, 5, 24, tzinfo=timezone.utc)
    sync_deprecated_chunks_to_chroma(coll, [chunk_a], deprecated_at=ts)

    final = coll.existing_payloads[chunk_a]
    assert final["validation_status"] == "approved"
    assert final["species_csv"] == "cat,dog"
    assert final["language"] == "en"
    assert final["page_start"] == 287
    assert final["is_deprecated"] is True


def test_sync_deprecated_handles_missing_chunk_id_gracefully():
    """If a chunk_id wasn't in Chroma (Phase 1 push hadn't pushed it yet),
    we count it as 'missing' and skip — not a hard error."""
    chunk_a, chunk_b = str(uuid4()), str(uuid4())
    coll = _FakeCollection(existing_payloads={
        chunk_a: {"validation_status": "approved"},
        # chunk_b deliberately not pushed yet.
    })
    ts = datetime(2026, 5, 24, tzinfo=timezone.utc)

    result = sync_deprecated_chunks_to_chroma(
        coll, [chunk_a, chunk_b], deprecated_at=ts,
    )
    assert result.updated == 1
    assert result.missing == 1
    # Only one update call — only for the chunk that exists.
    assert len(coll.update_calls) == 1
    assert coll.update_calls[0]["ids"] == [chunk_a]


def test_sync_deprecated_empty_list_is_noop():
    coll = _FakeCollection(existing_payloads={})
    ts = datetime(2026, 5, 24, tzinfo=timezone.utc)
    result = sync_deprecated_chunks_to_chroma(coll, [], deprecated_at=ts)
    assert result.updated == 0
    assert result.missing == 0
    assert coll.update_calls == []


def test_sync_deprecated_batches_in_single_update_call():
    """Multiple chunks → ONE update call with batched ids/metadatas — Chroma
    is much faster on bulk update than N single updates."""
    ids = [str(uuid4()) for _ in range(5)]
    coll = _FakeCollection(existing_payloads={
        i: {"validation_status": "approved"} for i in ids
    })
    ts = datetime(2026, 5, 24, tzinfo=timezone.utc)
    sync_deprecated_chunks_to_chroma(coll, ids, deprecated_at=ts)

    assert len(coll.update_calls) == 1
    assert len(coll.update_calls[0]["ids"]) == 5


# ── undeprecate-direction (curator override / Phase 4.5 unarchive) ──────────


def test_sync_undeprecate_clears_deprecation_flags():
    chunk_a = str(uuid4())
    coll = _FakeCollection(existing_payloads={
        chunk_a: {
            "validation_status": "approved",
            "is_deprecated": True,
            "deprecated_at": "2026-05-24T10:00:00+00:00",
        },
    })
    result = sync_undeprecate_chunks_to_chroma(coll, [chunk_a])

    assert result.updated == 1
    final = coll.existing_payloads[chunk_a]
    assert final["is_deprecated"] is False
    # deprecated_at gets cleared via empty-string sentinel (Chroma doesn't
    # accept None scalar in metadata reliably across versions).
    assert final.get("deprecated_at") in ("", None)
