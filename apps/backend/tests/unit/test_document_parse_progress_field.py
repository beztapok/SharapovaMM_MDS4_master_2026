"""Phase 1 UX-polish §12.5 / FR-UX18 — DocumentRead.parse_progress field tests.

Locks the contract for AC-UX18.1: ``GET /api/documents`` JSON response
exposes ``parse_progress`` dict for every item, enabling the list view
to render inline "X% (current/total)" indicators without an extra
request per document.

Why this needs a dedicated test: ``parse_progress`` is a JSONB column,
not a computed field; a future schema refactor could trivially drop
it from ``DocumentRead`` (e.g. by replacing the model with a stripped
DTO). This test catches that drop.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from vetdoc.api import documents as documents_api
from vetdoc.schemas.document import DocumentRead


def _doc_attrs(*, status="parsing", parse_progress=None, **extras):
    base = {
        "id": uuid4(),
        "title": "Test Doc",
        "filename": "test.pdf",
        "language": "en",
        "status": status,
        "error": None,
        "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
        "published_year": None,
        "edition": None,
        "authority_level": None,
        "supersedes_doc_id": None,
        "publisher": None,
        "published_month": None,
        "parse_ocr_used": None,
        "parse_ocr_detection_reason": None,
        "parse_progress": parse_progress,
    }
    base.update(extras)
    return base


class TestDocumentReadParseProgress:
    def test_parse_progress_passthrough_when_set(self):
        """Worker writes a heartbeat dict; DocumentRead surfaces it."""
        progress = {
            "current": 47,
            "total": 354,
            "percent": 13,
            "updated_at": "2026-05-25T10:00:00+00:00",
        }
        doc = DocumentRead.model_validate(
            _doc_attrs(status="parsing", parse_progress=progress)
        )
        assert doc.parse_progress == progress
        assert doc.parse_progress["percent"] == 13

    def test_parse_progress_none_before_first_heartbeat(self):
        """Heartbeat hasn't fired yet → field stays None."""
        doc = DocumentRead.model_validate(
            _doc_attrs(status="parsing", parse_progress=None)
        )
        assert doc.parse_progress is None

    def test_parse_progress_serializes_in_json(self):
        """The list view consumes parse_progress via JSON — verify it
        lands in ``model_dump`` output."""
        progress = {"current": 100, "total": 354, "percent": 28, "updated_at": "x"}
        doc = DocumentRead.model_validate(
            _doc_attrs(status="parsing", parse_progress=progress)
        )
        dumped = doc.model_dump()
        assert "parse_progress" in dumped
        assert dumped["parse_progress"] == progress

    def test_parse_progress_kept_on_terminal_status(self):
        """After ``parsed``, parse_progress dict stays in DB (it's the
        final heartbeat snapshot, useful for audit). Field still surfaces."""
        final = {"current": 354, "total": 354, "percent": 100, "updated_at": "x"}
        doc = DocumentRead.model_validate(
            _doc_attrs(status="parsed", parse_progress=final)
        )
        # Field surfaces even on terminal status; UI uses doc.status to
        # decide whether to render the indicator.
        assert doc.parse_progress == final


class TestDocumentsListExposesProgress:
    """AC-UX18.1 regression — GET /api/documents must include
    ``parse_progress`` per item."""

    async def test_list_endpoint_includes_parse_progress(self):
        parsing_doc = MagicMock(**_doc_attrs(
            status="parsing",
            parse_progress={
                "current": 58, "total": 354, "percent": 16,
                "updated_at": "2026-05-25T10:00:00+00:00",
            },
        ))
        not_started_doc = MagicMock(**_doc_attrs(
            status="parsing", parse_progress=None,
        ))
        parsed_doc = MagicMock(**_doc_attrs(
            status="parsed",
            parse_progress={
                "current": 100, "total": 100, "percent": 100,
                "updated_at": "2026-05-25T09:00:00+00:00",
            },
        ))

        result_obj = MagicMock()
        result_obj.scalars.return_value.all.return_value = [
            parsing_doc, not_started_doc, parsed_doc,
        ]
        session = MagicMock()
        session.execute = AsyncMock(return_value=result_obj)
        session.scalar = AsyncMock(return_value=3)

        response = await documents_api.list_documents(session)

        assert response.total == 3
        # Active parsing — progress visible
        items_with_progress = [
            i for i in response.items
            if i.parse_progress is not None and i.parse_progress.get("percent") == 16
        ]
        assert len(items_with_progress) == 1
        # Just-started parsing — progress null
        items_no_progress = [
            i for i in response.items
            if i.status == "parsing" and i.parse_progress is None
        ]
        assert len(items_no_progress) == 1
        # Parsed — progress retained as final heartbeat
        items_parsed = [
            i for i in response.items
            if i.status == "parsed" and i.parse_progress is not None
        ]
        assert len(items_parsed) == 1
        assert items_parsed[0].parse_progress["percent"] == 100
