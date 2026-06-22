"""Phase 1 UX-polish §12.4 / AC-UX13.6 — DocumentRead.is_stuck regression tests.

Bug discovered 2026-05-25 via UI inspection:
  * /documents (list view) showed "Parsing" pill on row → curator thinks
    things are progressing.
  * /documents/{id} (detail view) showed red banner "Parsing stuck, no
    heartbeat for 44 min" thanks to /parse-progress endpoint's inspect
    check.
  * **Inconsistent**: same document, two different UX signals depending
    on which page the curator opens.

Root cause: list view rendered ``documents.status`` directly with no
staleness awareness. The detail endpoint had a custom derivation
(``_build_progress_snapshot``) but the list view never read it.

Fix: ``DocumentRead`` gained a Pydantic ``computed_field`` ``is_stuck``
that the list view consumes. Both views now share the staleness rule
via ``vetdoc.core.parse_health.is_parse_stuck``.

These tests lock the matrix:
  * fresh parsing → is_stuck = False
  * stale parsing (> 30 min) → is_stuck = True
  * any terminal status (parsed/failed/pushed/...) → is_stuck = False
    regardless of age
  * naive datetime → treated as UTC (defensive)

PLUS a regression test that ``GET /api/documents`` exposes the field
in JSON, so a future schema refactor can't silently drop it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from vetdoc.api import documents as documents_api
from vetdoc.core.parse_health import (
    STALE_PARSE_MINUTES,
    is_parse_stuck,
)
from vetdoc.schemas.document import DocumentRead


def _ts_ago(minutes: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def _doc_attrs(*, status="parsing", updated_minutes_ago=0.0, **extras):
    """Build a dict the Pydantic model can validate. Single source for
    the doc shape used in DocumentRead.model_validate.
    """
    base = {
        "id": uuid4(),
        "title": "Test Doc",
        "filename": "test.pdf",
        "language": "en",
        "status": status,
        "error": None,
        "created_at": _ts_ago(60),
        "updated_at": _ts_ago(updated_minutes_ago),
        "published_year": None,
        "edition": None,
        "authority_level": None,
        "supersedes_doc_id": None,
        "publisher": None,
        "published_month": None,
        "parse_ocr_used": None,
        "parse_ocr_detection_reason": None,
        "parse_progress": None,
    }
    base.update(extras)
    return base


# ─────────────────────────── pure predicate ──────────────────────────────────


class TestIsParseStuckPredicate:
    """Document the predicate contract; same rule must be used by both
    DocumentRead.is_stuck (list) and api.documents._build_progress_snapshot
    (detail with inspect)."""

    def test_fresh_parsing_not_stuck(self):
        assert is_parse_stuck("parsing", _ts_ago(1)) is False

    def test_just_under_threshold_not_stuck(self):
        """29 min < 30 min cutoff — worker may still be mid-page."""
        assert is_parse_stuck("parsing", _ts_ago(29)) is False

    def test_just_over_threshold_is_stuck(self):
        """31 min > 30 min cutoff — flag suspicious."""
        assert is_parse_stuck("parsing", _ts_ago(31)) is True

    @pytest.mark.parametrize("terminal_status", [
        "parsed", "failed", "parse_approved", "chunked", "validated",
        "pushed", "parse_reviewing", "pending",
    ])
    def test_terminal_status_never_stuck(self, terminal_status):
        """Stale rows in any non-parsing state are NOT stuck — they're
        either done or not yet started."""
        assert is_parse_stuck(terminal_status, _ts_ago(120)) is False

    def test_naive_datetime_treated_as_utc(self):
        """Defensive: callers passing naive datetimes shouldn't crash —
        the predicate normalizes to UTC."""
        naive = datetime.utcnow() - timedelta(minutes=45)
        # Should not raise; should return True (45 min > 30 min).
        assert is_parse_stuck("parsing", naive) is True

    def test_injectable_clock_for_deterministic_tests(self):
        """``now`` parameter lets tests pin the clock — useful when
        validating boundary behavior under fast-running CI."""
        anchor = datetime(2026, 5, 25, 12, 0, 0, tzinfo=timezone.utc)
        # 35 min before anchor → stuck.
        updated = anchor - timedelta(minutes=35)
        assert is_parse_stuck("parsing", updated, now=anchor) is True
        # 25 min before anchor → not stuck.
        updated2 = anchor - timedelta(minutes=25)
        assert is_parse_stuck("parsing", updated2, now=anchor) is False

    def test_threshold_constant_is_30_minutes(self):
        """Lock the published threshold. Changing it is a spec change
        AND requires sync with the frontend's reconcile button copy."""
        assert STALE_PARSE_MINUTES == 30


# ─────────────────────────── DocumentRead.is_stuck ──────────────────────────


class TestDocumentReadIsStuck:
    """Verifies the computed_field surfaces correctly through Pydantic
    model_validate — what the list endpoint actually serializes."""

    def test_fresh_parsing_doc_not_stuck(self):
        doc = DocumentRead.model_validate(
            _doc_attrs(status="parsing", updated_minutes_ago=2)
        )
        assert doc.is_stuck is False

    def test_stale_parsing_doc_is_stuck(self):
        """The canonical bug case — list view used to show only
        ``status='parsing'``; now ``is_stuck=True`` lets the list
        render a red indicator."""
        doc = DocumentRead.model_validate(
            _doc_attrs(status="parsing", updated_minutes_ago=45)
        )
        assert doc.is_stuck is True

    def test_stale_parsed_doc_not_stuck(self):
        """Old completed document is not stuck — it's done."""
        doc = DocumentRead.model_validate(
            _doc_attrs(status="parsed", updated_minutes_ago=120)
        )
        assert doc.is_stuck is False

    def test_stale_failed_doc_not_stuck(self):
        doc = DocumentRead.model_validate(
            _doc_attrs(status="failed", updated_minutes_ago=120)
        )
        assert doc.is_stuck is False

    def test_is_stuck_field_serializes_in_json(self):
        """The list view consumes is_stuck via JSON — verify it lands
        in ``model_dump`` output (not just an attribute hidden from
        FastAPI's response serializer)."""
        doc = DocumentRead.model_validate(
            _doc_attrs(status="parsing", updated_minutes_ago=45)
        )
        dumped = doc.model_dump()
        assert "is_stuck" in dumped
        assert dumped["is_stuck"] is True


# ─────────────────── GET /documents response shape ──────────────────────────


class TestDocumentListEndpoint:
    """Regression: ``GET /api/documents`` MUST return ``is_stuck`` on
    every item so the list view can render the indicator. This test
    catches future refactors that accidentally use a different
    DocumentRead variant without the computed field."""

    async def test_list_endpoint_includes_is_stuck_per_item(self):
        # Mock session: two docs, one stale-parsing, one parsed.
        stale_doc = MagicMock(**_doc_attrs(
            status="parsing", updated_minutes_ago=45,
        ))
        fresh_doc = MagicMock(**_doc_attrs(
            status="parsed", updated_minutes_ago=10,
        ))

        result_obj = MagicMock()
        result_obj.scalars.return_value.all.return_value = [stale_doc, fresh_doc]

        session = MagicMock()
        session.execute = AsyncMock(return_value=result_obj)
        session.scalar = AsyncMock(return_value=2)

        response = await documents_api.list_documents(session)

        assert response.total == 2
        assert len(response.items) == 2
        # Item 0 — stale parsing — must surface is_stuck=True
        stale_item = next(
            i for i in response.items if i.status == "parsing"
        )
        assert stale_item.is_stuck is True
        # Item 1 — fresh parsed — must surface is_stuck=False
        parsed_item = next(
            i for i in response.items if i.status == "parsed"
        )
        assert parsed_item.is_stuck is False
