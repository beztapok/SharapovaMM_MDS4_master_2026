"""Phase 4 Sprint 2 — auto-resolver tests for low-stakes conflicts.

``auto_resolve_low_stakes`` picks a winner side using lexicographic order
on (authority_rank, published_year). Returns the bilateral resolution
dict — but for low-stakes the caller does NOT write deprecated_at on
chunks; the dict is informational only.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5 (severity classifier
+ auto-resolver section).
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §6.3.
"""

from __future__ import annotations

from dataclasses import dataclass

from vetdoc_agent.core.conflict_resolver import (
    AUTHORITY_RANK,
    auto_resolve_low_stakes,
)


@dataclass
class FakeDoc:
    """Minimal stand-in for DocumentORM — only fields the resolver reads.

    ``published_month`` defaults to None so existing test fixtures
    that pre-date Alembic 0013 stay green (resolver treats missing
    month as 0 via ``getattr``)."""
    authority_level: str | None
    published_year: int | None
    published_month: int | None = None


class TestAuthorityRankMap:
    def test_four_levels_present(self):
        assert set(AUTHORITY_RANK.keys()) == {
            "peer_reviewed", "guideline", "textbook", "clinic_internal",
        }

    def test_peer_reviewed_highest(self):
        assert AUTHORITY_RANK["peer_reviewed"] > AUTHORITY_RANK["guideline"]

    def test_guideline_above_textbook(self):
        assert AUTHORITY_RANK["guideline"] > AUTHORITY_RANK["textbook"]

    def test_textbook_above_clinic_internal(self):
        assert AUTHORITY_RANK["textbook"] > AUTHORITY_RANK["clinic_internal"]


# ── Resolver: authority dominates ───────────────────────────────────────────


class TestResolverByAuthority:
    def test_higher_authority_incoming_wins(self):
        """Incoming peer_reviewed beats existing textbook."""
        existing = FakeDoc(authority_level="textbook", published_year=2020)
        incoming = FakeDoc(authority_level="peer_reviewed", published_year=2018)
        result = auto_resolve_low_stakes(existing, incoming)
        assert result == {
            "existing_action": "archive", "incoming_action": "current",
        }

    def test_higher_authority_existing_wins(self):
        existing = FakeDoc(authority_level="peer_reviewed", published_year=2018)
        incoming = FakeDoc(authority_level="textbook", published_year=2024)
        result = auto_resolve_low_stakes(existing, incoming)
        assert result == {
            "existing_action": "current", "incoming_action": "archive",
        }

    def test_authority_outweighs_recency(self):
        """A 2024 textbook does NOT beat a 2010 peer-reviewed paper."""
        existing = FakeDoc(authority_level="peer_reviewed", published_year=2010)
        incoming = FakeDoc(authority_level="clinic_internal", published_year=2024)
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "current"
        assert result["incoming_action"] == "archive"


# ── Resolver: year tiebreak ─────────────────────────────────────────────────


class TestResolverByYearTiebreak:
    def test_same_authority_newer_year_incoming_wins(self):
        existing = FakeDoc(authority_level="guideline", published_year=2018)
        incoming = FakeDoc(authority_level="guideline", published_year=2024)
        result = auto_resolve_low_stakes(existing, incoming)
        assert result == {
            "existing_action": "archive", "incoming_action": "current",
        }

    def test_same_authority_newer_year_existing_wins(self):
        existing = FakeDoc(authority_level="guideline", published_year=2024)
        incoming = FakeDoc(authority_level="guideline", published_year=2018)
        result = auto_resolve_low_stakes(existing, incoming)
        assert result == {
            "existing_action": "current", "incoming_action": "archive",
        }


# ── Resolver: NULL handling ─────────────────────────────────────────────────


class TestResolverNullHandling:
    def test_null_authority_defaults_to_clinic_internal_lowest(self):
        """Document without authority_level is treated as clinic_internal
        (lowest tier) — protect the trustworthy sources from being
        overridden by silently un-tagged uploads."""
        existing = FakeDoc(authority_level="textbook", published_year=2018)
        incoming = FakeDoc(authority_level=None, published_year=2024)
        result = auto_resolve_low_stakes(existing, incoming)
        # Textbook (rank 2) > None=clinic_internal (rank 1) → existing wins
        # despite incoming being newer.
        assert result["existing_action"] == "current"
        assert result["incoming_action"] == "archive"

    def test_both_null_authority_falls_to_year(self):
        existing = FakeDoc(authority_level=None, published_year=2018)
        incoming = FakeDoc(authority_level=None, published_year=2024)
        result = auto_resolve_low_stakes(existing, incoming)
        # Both clinic_internal → year tiebreak → incoming wins.
        assert result["existing_action"] == "archive"
        assert result["incoming_action"] == "current"

    def test_both_null_everywhere_defaults_existing_wins(self):
        """No info on either side → safest default: keep current state
        (do not archive the existing entry that someone already trusted
        enough to upload first)."""
        existing = FakeDoc(authority_level=None, published_year=None)
        incoming = FakeDoc(authority_level=None, published_year=None)
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "current"
        assert result["incoming_action"] == "archive"

    def test_null_year_treated_as_zero(self):
        """Doc without published_year loses to any dated doc at same rank."""
        existing = FakeDoc(authority_level="guideline", published_year=None)
        incoming = FakeDoc(authority_level="guideline", published_year=2018)
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "archive"
        assert result["incoming_action"] == "current"


# ── Resolver: exact ties ────────────────────────────────────────────────────


class TestResolverExactTie:
    def test_identical_metadata_defaults_existing_wins(self):
        """Same authority, same year — safe default: keep existing as
        current (we have no reason to overturn the prior decision)."""
        existing = FakeDoc(authority_level="guideline", published_year=2020)
        incoming = FakeDoc(authority_level="guideline", published_year=2020)
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "current"
        assert result["incoming_action"] == "archive"


# ── Resolver: month-granular tiebreak (Alembic 0013) ───────────────────────


class TestResolverByMonth:
    """Same authority + same year — published_month decides.

    Real-world driver: BSAVA / ESCCAP often publish multiple updates
    per year. Year alone forces the resolver to default-tiebreak
    (existing wins), which is wrong when the newer publication of
    the same year should obviously supersede.
    """

    def test_same_year_newer_month_incoming_wins(self):
        """BSAVA 2024 March vs BSAVA 2024 September — September wins."""
        existing = FakeDoc(
            authority_level="guideline", published_year=2024, published_month=3,
        )
        incoming = FakeDoc(
            authority_level="guideline", published_year=2024, published_month=9,
        )
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "archive"
        assert result["incoming_action"] == "current"

    def test_same_year_newer_month_existing_wins(self):
        """Symmetric — existing later in year, incoming earlier."""
        existing = FakeDoc(
            authority_level="guideline", published_year=2024, published_month=11,
        )
        incoming = FakeDoc(
            authority_level="guideline", published_year=2024, published_month=4,
        )
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "current"
        assert result["incoming_action"] == "archive"

    def test_known_month_beats_null_month_same_year(self):
        """NULL month treated as 0 → known-month side wins."""
        existing = FakeDoc(
            authority_level="guideline", published_year=2024, published_month=None,
        )
        incoming = FakeDoc(
            authority_level="guideline", published_year=2024, published_month=2,
        )
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "archive"
        assert result["incoming_action"] == "current"

    def test_both_null_month_falls_to_year_tiebreak_default(self):
        """When both sides lack month AND year ties — falls through to
        the exact-tie default (existing wins)."""
        existing = FakeDoc(
            authority_level="guideline", published_year=2024, published_month=None,
        )
        incoming = FakeDoc(
            authority_level="guideline", published_year=2024, published_month=None,
        )
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "current"
        assert result["incoming_action"] == "archive"

    def test_authority_still_dominates_year_month(self):
        """A peer_reviewed paper from 2020 January STILL wins over a
        guideline from 2024 December — authority is the top-tier
        lex key; month/year are tiebreaks WITHIN authority."""
        existing = FakeDoc(
            authority_level="peer_reviewed",
            published_year=2020, published_month=1,
        )
        incoming = FakeDoc(
            authority_level="guideline",
            published_year=2024, published_month=12,
        )
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "current"
        assert result["incoming_action"] == "archive"

    def test_year_dominates_month(self):
        """Newer year + earlier month beats older year + later month."""
        existing = FakeDoc(
            authority_level="guideline",
            published_year=2023, published_month=12,
        )
        incoming = FakeDoc(
            authority_level="guideline",
            published_year=2024, published_month=1,
        )
        result = auto_resolve_low_stakes(existing, incoming)
        assert result["existing_action"] == "archive"
        assert result["incoming_action"] == "current"
