"""Phase 5 Sprint 4 — parse_pdf → llm_curator_full_pass enqueue hook tests.

Tests the **gatekeeper** between the parse pipeline and the LLM
curator. The hook runs inside ``parsing_tasks.parse_pdf`` finalize
(after status='parsed' commit) and must:

  * Compute the FR-8 estimate.
  * Write ``llm_cost_estimate_usd`` to the document.
  * For green/amber tier → enqueue ``llm_curator_full_pass.delay(...)``.
  * For red tier → set ``llm_skipped_reason="cost_too_high"``, **DO NOT
    enqueue**. This is the canonical AC-10 assertion: zero Bedrock
    calls (which means zero ``.delay()`` calls) when the gate fires.
  * ``llm_curator_enabled=False`` settings switch → never enqueue,
    set skip reason "user_disabled".
  * Estimator exception or broker outage → graceful skip, parse_pdf
    keeps going (LLM is advisory per INV-9).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from vetdoc.workers.parsing_tasks import _enqueue_llm_curator_if_allowed


def _make_doc():
    """Minimal DocumentORM stub with the columns the hook writes to."""
    doc = MagicMock()
    doc.id = "doc-xyz"
    doc.llm_cost_estimate_usd = None
    doc.llm_skipped_reason = None
    return doc


class TestTierGating:
    """The 4-tier gate decides between enqueue / skip with reason.
    See specs/phase-5-llm-curator/spec.md §NFR-1."""

    def test_green_tier_enqueues(self):
        """44-page ESCCAP GL5 (~$0.53) — auto-enqueue, no skip reason."""
        doc = _make_doc()
        with patch(
            "vetdoc.workers.llm_curator_tasks.llm_curator_full_pass.delay",
        ) as enqueue:
            _enqueue_llm_curator_if_allowed(session=MagicMock(), doc=doc, total_pages=44)

        enqueue.assert_called_once_with(str(doc.id))
        assert doc.llm_cost_estimate_usd is not None
        assert doc.llm_cost_estimate_usd < 2.0  # green tier
        assert doc.llm_skipped_reason is None

    def test_amber_tier_enqueues_with_estimate_set(self):
        """200-page book (~$2.40) — auto-enqueue but in amber range."""
        doc = _make_doc()
        with patch(
            "vetdoc.workers.llm_curator_tasks.llm_curator_full_pass.delay",
        ) as enqueue:
            _enqueue_llm_curator_if_allowed(session=MagicMock(), doc=doc, total_pages=200)

        enqueue.assert_called_once()
        assert 2.0 < doc.llm_cost_estimate_usd < 10.0  # amber
        assert doc.llm_skipped_reason is None

    def test_red_tier_does_not_enqueue_AC10(self):
        """The canonical AC-10 case: 1500-page Small Animal IM (~$18)
        must NOT trigger any Bedrock call. The .delay() proxy stands in
        for the Celery task; zero invocations means no API request can
        be made for this document until force-run."""
        doc = _make_doc()
        with patch(
            "vetdoc.workers.llm_curator_tasks.llm_curator_full_pass.delay",
        ) as enqueue:
            _enqueue_llm_curator_if_allowed(session=MagicMock(), doc=doc, total_pages=1500)

        enqueue.assert_not_called()  # ← AC-10 zero-call assertion
        assert doc.llm_cost_estimate_usd is not None
        assert doc.llm_cost_estimate_usd > 10.0  # red tier
        assert doc.llm_skipped_reason == "cost_too_high"

    def test_clears_prior_skip_reason_on_re_parse(self):
        """A doc previously skipped (red) that gets a re-parse to fewer
        pages (green) should clear its skip reason so auto-flow works."""
        doc = _make_doc()
        doc.llm_skipped_reason = "cost_too_high"  # pre-existing
        with patch(
            "vetdoc.workers.llm_curator_tasks.llm_curator_full_pass.delay",
        ):
            _enqueue_llm_curator_if_allowed(session=MagicMock(), doc=doc, total_pages=44)

        assert doc.llm_skipped_reason is None


class TestKillSwitch:
    """``settings.llm_curator_enabled=False`` is the hard off-switch
    for budget-constrained environments or locked Bedrock accounts."""

    def test_disabled_setting_skips_without_estimate(self):
        doc = _make_doc()
        mock_settings = MagicMock()
        mock_settings.llm_curator_enabled = False
        with (
            patch("vetdoc.workers.parsing_tasks.get_settings", return_value=mock_settings),
            patch(
                "vetdoc.workers.llm_curator_tasks.llm_curator_full_pass.delay",
            ) as enqueue,
        ):
            _enqueue_llm_curator_if_allowed(session=MagicMock(), doc=doc, total_pages=44)

        enqueue.assert_not_called()
        assert doc.llm_skipped_reason == "user_disabled"
        # No estimate even computed — the kill-switch short-circuits.
        assert doc.llm_cost_estimate_usd is None


class TestFailureIsolation:
    """LLM curator is advisory (INV-9). Failures here MUST NOT break
    parse_pdf — heuristic flow stays alive."""

    def test_estimator_exception_does_not_raise(self):
        """If the estimator crashes for any reason, the hook logs and
        returns; parse_pdf finishes normally."""
        doc = _make_doc()
        with (
            patch(
                "vetdoc.core.llm_pricing.estimate_curator_cost",
                side_effect=RuntimeError("estimator bug"),
            ),
            patch(
                "vetdoc.workers.llm_curator_tasks.llm_curator_full_pass.delay",
            ) as enqueue,
        ):
            # MUST NOT raise.
            _enqueue_llm_curator_if_allowed(session=MagicMock(), doc=doc, total_pages=44)

        enqueue.assert_not_called()
        # Estimate not set — caller can re-trigger after fix.
        assert doc.llm_cost_estimate_usd is None

    def test_broker_outage_does_not_raise(self):
        """Celery .delay() failure (broker unreachable) is caught;
        estimate is still recorded so a manual re-trigger can succeed."""
        doc = _make_doc()
        with patch(
            "vetdoc.workers.llm_curator_tasks.llm_curator_full_pass.delay",
            side_effect=ConnectionError("redis down"),
        ):
            # MUST NOT raise.
            _enqueue_llm_curator_if_allowed(session=MagicMock(), doc=doc, total_pages=44)

        # Estimate IS set even though enqueue failed — partial progress
        # better than full reset.
        assert doc.llm_cost_estimate_usd is not None
        assert doc.llm_cost_estimate_usd < 2.0
