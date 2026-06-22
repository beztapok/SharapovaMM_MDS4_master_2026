"""Pydantic schema tests for Phase 5 LLM Curator role-pass output.

These tests enforce the validation gate that catches malformed LLM
output (which happens despite strict prompts — Bedrock occasionally
invents fields, returns invalid role labels, or skips the version
stamp). The orchestrator translates a ValidationError into a
``llm_failed`` page flag without crashing the whole pass (NFR-3).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from vetdoc.infrastructure.llm.verdict_schemas import (
    ALLOWED_ROLES,
    RolePassResult,
    RoleVerdict,
)


# ─────────────────────────── RoleVerdict ─────────────────────────────────────


class TestRoleVerdictValidShapes:
    def test_minimal_valid_verdict_parses(self):
        v = RoleVerdict(
            self_ref="#/texts/45",
            role="body_text",
            confidence=0.85,
            reason="Medical paragraph.",
        )
        assert v.self_ref == "#/texts/45"
        assert v.role == "body_text"
        assert v.confidence == 0.85

    def test_all_allowed_roles_parse(self):
        """Each role from ALLOWED_ROLES must be accepted — drift between
        Pydantic literal and ALLOWED_ROLES tuple breaks one or the
        other silently."""
        for role in ALLOWED_ROLES:
            v = RoleVerdict(
                self_ref="#/texts/1",
                role=role,
                confidence=0.9,
                reason="ok",
            )
            assert v.role == role

    def test_confidence_at_bounds(self):
        """0.0 and 1.0 are valid inclusive."""
        v_low = RoleVerdict(
            self_ref="#/texts/1", role="body_text", confidence=0.0, reason="low",
        )
        v_high = RoleVerdict(
            self_ref="#/texts/1", role="body_text", confidence=1.0, reason="cert",
        )
        assert v_low.confidence == 0.0
        assert v_high.confidence == 1.0


class TestRoleVerdictRejects:
    def test_self_ref_without_pointer_prefix(self):
        with pytest.raises(ValidationError):
            RoleVerdict(
                self_ref="texts/45",  # missing '#/' prefix
                role="body_text", confidence=0.9, reason="ok",
            )

    def test_invalid_role_label(self):
        with pytest.raises(ValidationError):
            RoleVerdict(
                self_ref="#/texts/1",
                role="not_a_real_role",
                confidence=0.9,
                reason="ok",
            )

    def test_confidence_out_of_range(self):
        with pytest.raises(ValidationError):
            RoleVerdict(
                self_ref="#/texts/1", role="body_text", confidence=1.5, reason="ok",
            )
        with pytest.raises(ValidationError):
            RoleVerdict(
                self_ref="#/texts/1", role="body_text", confidence=-0.1, reason="ok",
            )

    def test_extra_field_rejected(self):
        """extra='forbid' — Bedrock sometimes adds fields we didn't ask for.
        Catch silently so audit fields stay canonical."""
        with pytest.raises(ValidationError):
            RoleVerdict(
                self_ref="#/texts/1",
                role="body_text",
                confidence=0.9,
                reason="ok",
                fabricated_field="bad",
            )

    def test_empty_self_ref_rejected(self):
        with pytest.raises(ValidationError):
            RoleVerdict(
                self_ref="",
                role="body_text", confidence=0.9, reason="ok",
            )

    def test_reason_too_long_rejected(self):
        """Reason capped at 200 chars to prevent token bloat in audit."""
        with pytest.raises(ValidationError):
            RoleVerdict(
                self_ref="#/texts/1",
                role="body_text",
                confidence=0.9,
                reason="x" * 201,
            )


# ────────────────────────── RolePassResult ───────────────────────────────────


class TestRolePassResultValid:
    def test_minimal_valid_pass_parses(self):
        r = RolePassResult(
            prompt_version="role-v1",
            verdicts=[
                {
                    "self_ref": "#/texts/1",
                    "role": "body_text",
                    "confidence": 0.9,
                    "reason": "ok",
                }
            ],
        )
        assert r.prompt_version == "role-v1"
        assert len(r.verdicts) == 1

    def test_multi_verdict_pass_parses(self):
        verdicts = [
            {"self_ref": f"#/texts/{i}", "role": "body_text",
             "confidence": 0.9, "reason": "ok"}
            for i in range(50)
        ]
        r = RolePassResult(prompt_version="role-v1", verdicts=verdicts)
        assert len(r.verdicts) == 50


class TestRolePassResultRejects:
    def test_empty_verdicts_rejected(self):
        """min_length=1 — a page with zero verdicts is a malformed pass."""
        with pytest.raises(ValidationError):
            RolePassResult(prompt_version="role-v1", verdicts=[])

    def test_missing_prompt_version_rejected(self):
        with pytest.raises(ValidationError):
            RolePassResult(verdicts=[
                {"self_ref": "#/texts/1", "role": "body_text",
                 "confidence": 0.9, "reason": "ok"}
            ])

    def test_wrong_prompt_version_prefix_rejected(self):
        """Bedrock might echo back 'v1' alone instead of 'role-v1'.
        We catch that early to keep audit traceable."""
        with pytest.raises(ValidationError):
            RolePassResult(prompt_version="v1", verdicts=[
                {"self_ref": "#/texts/1", "role": "body_text",
                 "confidence": 0.9, "reason": "ok"}
            ])

    def test_extra_field_at_top_level_rejected(self):
        with pytest.raises(ValidationError):
            RolePassResult(
                prompt_version="role-v1",
                verdicts=[{"self_ref": "#/texts/1", "role": "body_text",
                           "confidence": 0.9, "reason": "ok"}],
                fabricated="bad",
            )


class TestGroupHintValid:
    def test_minimal_group(self):
        from vetdoc.infrastructure.llm.verdict_schemas import GroupHint
        g = GroupHint(
            kind="roman_ordered_list",
            members=["#/texts/45", "#/texts/47"],
            rationale="Roman I./II. methods under heading.",
        )
        assert g.kind == "roman_ordered_list"
        assert len(g.members) == 2

    def test_all_allowed_kinds_accepted(self):
        from vetdoc.infrastructure.llm.verdict_schemas import (
            ALLOWED_GROUP_KINDS,
            GroupHint,
        )
        for kind in ALLOWED_GROUP_KINDS:
            g = GroupHint(
                kind=kind,
                members=["#/texts/1", "#/texts/2"],
                rationale="ok",
            )
            assert g.kind == kind


class TestGroupHintRejects:
    def test_single_member_rejected(self):
        """min_length=2 — singleton 'groups' are not groups."""
        from vetdoc.infrastructure.llm.verdict_schemas import GroupHint
        with pytest.raises(ValidationError):
            GroupHint(
                kind="bullet_list",
                members=["#/texts/1"],
                rationale="just one",
            )

    def test_invalid_kind_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import GroupHint
        with pytest.raises(ValidationError):
            GroupHint(
                kind="fabricated_kind",
                members=["#/texts/1", "#/texts/2"],
                rationale="ok",
            )

    def test_malformed_member_ref_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import GroupHint
        with pytest.raises(ValidationError):
            GroupHint(
                kind="bullet_list",
                members=["texts/1", "#/texts/2"],  # first missing '#/'
                rationale="ok",
            )

    def test_duplicate_member_rejected(self):
        """Same self_ref appearing twice — LLM occasionally repeats refs."""
        from vetdoc.infrastructure.llm.verdict_schemas import GroupHint
        with pytest.raises(ValidationError):
            GroupHint(
                kind="bullet_list",
                members=["#/texts/1", "#/texts/1"],
                rationale="ok",
            )


class TestGroupPassResult:
    def test_empty_groups_valid(self):
        """Many pages have no groups — empty array is a valid output."""
        from vetdoc.infrastructure.llm.verdict_schemas import GroupPassResult
        r = GroupPassResult(prompt_version="group-v1", groups=[])
        assert r.groups == []

    def test_wrong_version_prefix_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import GroupPassResult
        with pytest.raises(ValidationError):
            GroupPassResult(prompt_version="role-v1", groups=[])

    def test_extra_field_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import GroupPassResult
        with pytest.raises(ValidationError):
            GroupPassResult(
                prompt_version="group-v1", groups=[], fabricated="bad",
            )


class TestMergeHintValid:
    def test_minimal_merge(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MergeHint
        m = MergeHint(
            merge_refs=["#/texts/45", "#/texts/46"],
            rationale="Wolbachia note extends melarsomine protocol.",
        )
        assert len(m.merge_refs) == 2


class TestMergeHintRejects:
    def test_single_ref_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MergeHint
        with pytest.raises(ValidationError):
            MergeHint(merge_refs=["#/texts/1"], rationale="just one")

    def test_duplicate_ref_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MergeHint
        with pytest.raises(ValidationError):
            MergeHint(
                merge_refs=["#/texts/1", "#/texts/1"], rationale="dup",
            )

    def test_wrong_version_prefix_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MergePassResult
        with pytest.raises(ValidationError):
            MergePassResult(prompt_version="group-v1", merges=[])


class TestMergePassResult:
    def test_empty_merges_valid(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MergePassResult
        r = MergePassResult(prompt_version="merge-v1", merges=[])
        assert r.merges == []


# ─────────────────────── Sprint 3: Metadata seed schemas ─────────────────────


class TestMetadataDrugSeed:
    def test_minimal_drug(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataDrugSeed
        d = MetadataDrugSeed(name="melarsomine dihydrochloride")
        assert d.name == "melarsomine dihydrochloride"
        assert d.species == []
        assert d.conditions == []
        assert d.dose is None

    def test_full_drug(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataDrugSeed
        d = MetadataDrugSeed(
            name="doxycycline", category="antibiotic", dose="10 mg/kg",
            route="PO", frequency="daily", duration="4 weeks",
            species=["dog"], conditions=["heartworm"],
            notes="Pre-treatment for melarsomine",
        )
        assert d.duration == "4 weeks"
        assert d.species == ["dog"]

    def test_empty_name_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataDrugSeed
        with pytest.raises(ValidationError):
            MetadataDrugSeed(name="")


class TestMetadataDosageSeed:
    def test_minimal_dosage(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataDosageSeed
        d = MetadataDosageSeed(
            drug="melarsomine", species="dog", amount="2.5", unit="mg/kg",
        )
        assert d.amount == "2.5"
        assert d.unit == "mg/kg"

    def test_amount_required(self):
        """Rule 4 contract — schema rejects empty amount even though it's
        a string field. Prevents 'small dose'-style fabrications."""
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataDosageSeed
        with pytest.raises(ValidationError):
            MetadataDosageSeed(drug="x", species="dog", amount="", unit="mg/kg")


class TestMetadataRelationSeed:
    def test_valid_relation(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataRelationSeed
        r = MetadataRelationSeed.model_validate({
            "from": "melarsomine", "type": "indicated_for",
            "to": "heartworm in dogs",
        })
        assert r.from_ == "melarsomine"
        assert r.type == "indicated_for"

    def test_invalid_relation_type_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataRelationSeed
        with pytest.raises(ValidationError):
            MetadataRelationSeed.model_validate({
                "from": "x", "type": "fabricated_rel", "to": "y",
            })

    def test_all_real_relations_accepted(self):
        """Every relation in domain/taxonomy.RELATION_TYPES must validate."""
        from vetdoc.domain.taxonomy import RELATION_TYPES
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataRelationSeed
        for rel in RELATION_TYPES:
            r = MetadataRelationSeed.model_validate({
                "from": "src", "type": rel, "to": "dst",
            })
            assert r.type == rel


class TestMetadataSeedPayload:
    def test_full_payload_parses(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataSeedPayload
        p = MetadataSeedPayload.model_validate({
            "prompt_version": "metadata-v1",
            "species": ["dog"], "topics": ["heartworm"],
            "drugs": [{
                "name": "melarsomine", "category": "antiparasitic",
                "dose": "2.5 mg/kg", "route": "IM",
                "species": ["dog"], "conditions": ["heartworm"],
            }],
            "conditions": ["heartworm"],
            "dosages": [{
                "drug": "melarsomine", "species": "dog",
                "amount": "2.5", "unit": "mg/kg", "route": "IM",
            }],
            "relations": [
                {"from": "melarsomine", "type": "indicated_for", "to": "heartworm"},
            ],
            "confidence": 0.94,
        })
        assert p.confidence == 0.94
        assert p.drugs[0].name == "melarsomine"
        assert p.relations[0].from_ == "melarsomine"

    def test_empty_arrays_valid(self):
        """Non-medical chunks (caption / section_header) return all-empty
        seed instead of fabricating. Important: confidence=0.0 signals
        to MetadataEditor that this is "nothing to pre-fill"."""
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataSeedPayload
        p = MetadataSeedPayload(prompt_version="metadata-v1", confidence=0.0)
        assert p.species == []
        assert p.drugs == []

    def test_confidence_out_of_bounds_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataSeedPayload
        with pytest.raises(ValidationError):
            MetadataSeedPayload(prompt_version="metadata-v1", confidence=1.5)

    def test_wrong_version_prefix_rejected(self):
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataSeedPayload
        with pytest.raises(ValidationError):
            MetadataSeedPayload(prompt_version="role-v1", confidence=0.5)

    def test_from_alias_round_trips(self):
        """Pydantic v2 alias: wire key 'from' (Python keyword) round-trips
        via ``model_dump(by_alias=True)`` so the JSONB stored in DB has
        the same key the LLM emitted (and that MetadataEditor reads)."""
        from vetdoc.infrastructure.llm.verdict_schemas import MetadataSeedPayload
        p = MetadataSeedPayload.model_validate({
            "prompt_version": "metadata-v1",
            "confidence": 0.5,
            "relations": [
                {"from": "a", "type": "indicated_for", "to": "b"},
            ],
        })
        dumped = p.model_dump(by_alias=True)
        assert dumped["relations"][0]["from"] == "a"
        assert "from_" not in dumped["relations"][0]


class TestRealWorldLLMOutput:
    """Smoke tests on plausible Bedrock outputs we might see in production."""

    def test_two_page_classification(self):
        """Typical: page with 5 elements, varied roles, varied confidence."""
        r = RolePassResult.model_validate({
            "prompt_version": "role-v1",
            "verdicts": [
                {"self_ref": "#/texts/100", "role": "section_header",
                 "confidence": 0.95, "reason": "2.1.2.g. Control"},
                {"self_ref": "#/texts/101", "role": "body_text",
                 "confidence": 0.88, "reason": "Long medical paragraph"},
                {"self_ref": "#/texts/102", "role": "caption",
                 "confidence": 1.0, "reason": "Table N: prefix"},
                {"self_ref": "#/texts/103", "role": "footnote",
                 "confidence": 0.92, "reason": "Digit marker reference"},
                {"self_ref": "#/texts/104", "role": "header_footer",
                 "confidence": 0.99, "reason": "page number"},
            ],
        })
        assert len(r.verdicts) == 5
        roles = [v.role for v in r.verdicts]
        assert "section_header" in roles
        assert "body_text" in roles
        assert "header_footer" in roles
