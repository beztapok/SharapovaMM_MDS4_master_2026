"""Phase 4 Sprint 2 — conflict severity classifier tests.

Closed mapping: dose/contradict/interaction → HITL_REQUIRED;
                category/naming/topic    → AUTO_RESOLVED.
Unknown type falls back to HITL_REQUIRED (safety-first: never auto-resolve
something we don't recognise).

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §6.1.
"""

from __future__ import annotations

import pytest

from vetdoc_agent.core.conflict_severity import (
    SEVERITY_BY_TYPE,
    classify_severity,
)


class TestHitlRequiredTypes:
    @pytest.mark.parametrize("conflict_type", ["dose", "contradict", "interaction"])
    def test_safety_critical_types_are_hitl(self, conflict_type):
        assert classify_severity(conflict_type) == "HITL_REQUIRED"


class TestAutoResolvedTypes:
    @pytest.mark.parametrize("conflict_type", ["category", "naming", "topic"])
    def test_admin_types_are_auto_resolved(self, conflict_type):
        assert classify_severity(conflict_type) == "AUTO_RESOLVED"


class TestFallback:
    def test_unknown_type_falls_back_to_hitl(self):
        """Safety-first: refusing to auto-resolve an unknown type
        protects against silent mis-handling of new conflict categories."""
        assert classify_severity("dosage_typo") == "HITL_REQUIRED"

    def test_empty_string_falls_back_to_hitl(self):
        assert classify_severity("") == "HITL_REQUIRED"

    def test_none_like_string_falls_back_to_hitl(self):
        assert classify_severity("none") == "HITL_REQUIRED"


class TestMappingIntegrity:
    def test_mapping_covers_exactly_six_canonical_types(self):
        assert set(SEVERITY_BY_TYPE.keys()) == {
            "dose", "contradict", "interaction",
            "category", "naming", "topic",
        }

    def test_only_two_severity_values_exist(self):
        assert set(SEVERITY_BY_TYPE.values()) == {"HITL_REQUIRED", "AUTO_RESOLVED"}

    def test_three_hitl_three_auto(self):
        hitl = [t for t, s in SEVERITY_BY_TYPE.items() if s == "HITL_REQUIRED"]
        auto = [t for t, s in SEVERITY_BY_TYPE.items() if s == "AUTO_RESOLVED"]
        assert len(hitl) == 3
        assert len(auto) == 3
