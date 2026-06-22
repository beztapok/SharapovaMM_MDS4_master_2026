"""Sanity tests for Phase 5 LLM Curator prompts.

These are NOT semantic tests — we can't unit-test "does the LLM make
correct decisions" without invoking Bedrock (covered by integration +
golden set, AC-4). What this file pins is the *shape contract* of the
prompts so a careless edit can't silently break:
  * JSON-only output instruction (otherwise output isn't parseable).
  * Versioning (otherwise audit trail loses traceability).
  * Closed-set role labels match Pydantic schema.
  * Few-shot examples are present (otherwise edge cases regress).
"""

from __future__ import annotations

from vetdoc.infrastructure.llm.curator_prompts import (
    CURRENT_GROUP_PROMPT,
    CURRENT_GROUP_VERSION,
    CURRENT_MERGE_PROMPT,
    CURRENT_MERGE_VERSION,
    CURRENT_METADATA_PROMPT,
    CURRENT_METADATA_VERSION,
    CURRENT_ROLE_PROMPT,
    CURRENT_ROLE_VERSION,
    PROMPT_ROLE_V1,
)
from vetdoc.infrastructure.llm.verdict_schemas import ALLOWED_ROLES


class TestPromptRoleV1Shape:
    def test_prompt_contains_json_only_instruction(self):
        """The orchestrator parses output as JSON — if the prompt doesn't
        forbid markdown fences / preambles, Bedrock often adds them."""
        prompt = PROMPT_ROLE_V1.lower()
        assert "raw json" in prompt or "json only" in prompt
        # Must explicitly forbid markdown fences
        assert "no markdown" in prompt or "markdown fences" in prompt

    def test_prompt_lists_all_allowed_roles(self):
        """Each role from the Pydantic ALLOWED_ROLES literal must appear
        in the prompt so the model knows the full enum. Missing labels =
        model fabricates new ones, schema validation rejects."""
        for role in ALLOWED_ROLES:
            assert role in PROMPT_ROLE_V1, (
                f"Role {role!r} missing from PROMPT_ROLE_V1 — schema/prompt drift."
            )

    def test_prompt_specifies_self_ref_format(self):
        """Orchestrator maps verdicts back to source elements by exact
        self_ref string. Prompt MUST tell model to copy self_ref verbatim."""
        assert "self_ref" in PROMPT_ROLE_V1
        assert "verbatim" in PROMPT_ROLE_V1.lower()

    def test_prompt_demands_confidence_field(self):
        """confidence is load-bearing for the disagreement spotlight
        (UC5-2). If the prompt doesn't ask for it, model often omits."""
        assert "confidence" in PROMPT_ROLE_V1

    def test_prompt_carries_few_shot_examples(self):
        """Real edge cases (isolated headers, Roman numerals, footnotes)
        live in few-shot — pinning so a careless edit can't drop them."""
        prompt = PROMPT_ROLE_V1
        assert "Example" in prompt or "EXAMPLE" in prompt
        # Specific edge cases that we've burned on in production:
        assert "Treatment" in prompt          # isolated section header (Ex A)
        assert "melarsomine" in prompt        # Roman numeral body (Ex B)
        assert "footnote" in prompt.lower()   # explicit footnote example (Ex C)

    def test_prompt_stamps_version(self):
        """Prompt must instruct the model to emit ``prompt_version`` in
        its output JSON so we can trace which prompt produced which
        verdict (NFR-5 reproducibility)."""
        assert "prompt_version" in PROMPT_ROLE_V1
        # Specific version label must match the alias.
        assert CURRENT_ROLE_VERSION in PROMPT_ROLE_V1


class TestVersionAliases:
    """Each pass has a CURRENT_*_PROMPT alias + CURRENT_*_VERSION constant
    that the orchestrator references. Versions follow a deterministic
    naming convention so audit + golden-set evaluation can group
    verdicts by prompt iteration."""

    def test_role_version_is_v1(self):
        """Sprint 1 ships v1. Subsequent prompt iterations bump to v2/v3."""
        assert CURRENT_ROLE_VERSION == "role-v1"

    def test_group_version_is_v1(self):
        assert CURRENT_GROUP_VERSION == "group-v1"

    def test_merge_version_is_v1(self):
        assert CURRENT_MERGE_VERSION == "merge-v1"

    def test_metadata_version_is_v1(self):
        assert CURRENT_METADATA_VERSION == "metadata-v1"

    def test_current_aliases_point_at_v1_prompts(self):
        """The CURRENT_*_PROMPT alias must point at the V1 constant. Drift
        means a prompt iteration was added without bumping the alias."""
        assert CURRENT_ROLE_PROMPT is PROMPT_ROLE_V1


class TestPlaceholderPromptsStillExist:
    """Sprints 2+ will fill these in. Until then, the constants must
    exist as importable strings (orchestrator import would fail otherwise)."""

    def test_group_prompt_is_importable_string(self):
        assert isinstance(CURRENT_GROUP_PROMPT, str)

    def test_merge_prompt_is_importable_string(self):
        assert isinstance(CURRENT_MERGE_PROMPT, str)

    def test_metadata_prompt_is_importable_string(self):
        assert isinstance(CURRENT_METADATA_PROMPT, str)


# ─────────────────────── Sprint 2: PROMPT_GROUP_V1 shape ─────────────────────


class TestPromptGroupV1Shape:
    """FR-2 group-pass prompt sanity tests."""

    def test_lists_all_allowed_group_kinds(self):
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_GROUP_V1
        from vetdoc.infrastructure.llm.verdict_schemas import ALLOWED_GROUP_KINDS

        for kind in ALLOWED_GROUP_KINDS:
            assert kind in PROMPT_GROUP_V1, (
                f"Group kind {kind!r} missing from PROMPT_GROUP_V1 — drift "
                f"between prompt and Pydantic literal."
            )

    def test_requires_consecutive_members(self):
        """Group members must be consecutive in reading order — rule 2 of the
        prompt makes this explicit."""
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_GROUP_V1
        assert "consecutive" in PROMPT_GROUP_V1.lower() or "reading order" in PROMPT_GROUP_V1.lower()

    def test_requires_min_two_members(self):
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_GROUP_V1
        # The prompt instructs ">= 2 members"; pinning the phrase loosely.
        assert "2" in PROMPT_GROUP_V1
        assert "single-element" in PROMPT_GROUP_V1.lower() or "≥ 2" in PROMPT_GROUP_V1

    def test_excludes_docling_pre_grouped(self):
        """Rule 4 — don't re-group items already inside a Docling group."""
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_GROUP_V1
        assert "pre-grouped" in PROMPT_GROUP_V1.lower() or "groups[n]" in PROMPT_GROUP_V1.lower()

    def test_carries_few_shot_examples(self):
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_GROUP_V1
        assert "EXAMPLES" in PROMPT_GROUP_V1
        assert "melarsomine" in PROMPT_GROUP_V1  # real ESCCAP page 22 case
        assert "Wolbachia" in PROMPT_GROUP_V1    # NB-note exclusion

    def test_stamps_version(self):
        from vetdoc.infrastructure.llm.curator_prompts import (
            CURRENT_GROUP_VERSION,
            PROMPT_GROUP_V1,
        )
        assert "prompt_version" in PROMPT_GROUP_V1
        assert CURRENT_GROUP_VERSION in PROMPT_GROUP_V1


class TestPromptMergeV1Shape:
    """FR-3 merge-pass prompt sanity tests."""

    def test_requires_min_two_refs(self):
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_MERGE_V1
        # Merges need ≥2 refs.
        assert "merge_refs" in PROMPT_MERGE_V1

    def test_advises_conservatism(self):
        """Rule 2 — be conservative, only merge when retrieval would
        clearly miss one side without the other."""
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_MERGE_V1
        assert "conservative" in PROMPT_MERGE_V1.lower()

    def test_forbids_merging_across_sections(self):
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_MERGE_V1
        assert "section_header" in PROMPT_MERGE_V1 or "topic shift" in PROMPT_MERGE_V1.lower()

    def test_carries_few_shot_with_melarsomine_wolbachia(self):
        """The canonical merge candidate — must appear in few-shot."""
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_MERGE_V1
        assert "melarsomine" in PROMPT_MERGE_V1
        assert "Wolbachia" in PROMPT_MERGE_V1

    def test_allows_empty_merges_array(self):
        """Many pages have no merge candidates — prompt must permit
        empty result instead of forcing model to fabricate."""
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_MERGE_V1
        assert "empty" in PROMPT_MERGE_V1.lower() or "merges: []" in PROMPT_MERGE_V1

    def test_stamps_version(self):
        from vetdoc.infrastructure.llm.curator_prompts import (
            CURRENT_MERGE_VERSION,
            PROMPT_MERGE_V1,
        )
        assert "prompt_version" in PROMPT_MERGE_V1
        assert CURRENT_MERGE_VERSION in PROMPT_MERGE_V1


# ─────────────────────── Sprint 3: PROMPT_METADATA_V1 shape ──────────────────


class TestPromptMetadataV1Shape:
    """FR-4 metadata-pass prompt sanity tests."""

    def test_lists_closed_drug_categories(self):
        """All DRUG_CATEGORIES values must appear in the prompt — otherwise
        LLM will invent categories that fail downstream Pydantic checks
        once the curator commits."""
        from vetdoc.domain.taxonomy import DRUG_CATEGORIES
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_METADATA_V1
        for cat in DRUG_CATEGORIES:
            assert cat in PROMPT_METADATA_V1, (
                f"Drug category {cat!r} missing from PROMPT_METADATA_V1."
            )

    def test_lists_closed_relation_types(self):
        from vetdoc.domain.taxonomy import RELATION_TYPES
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_METADATA_V1
        for rel in RELATION_TYPES:
            assert rel in PROMPT_METADATA_V1, (
                f"Relation type {rel!r} missing from PROMPT_METADATA_V1."
            )

    def test_lists_valid_species(self):
        """At least the core species (cat/dog/cattle) must be present."""
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_METADATA_V1
        for sp in ("cat", "dog", "cattle", "sheep"):
            assert sp in PROMPT_METADATA_V1

    def test_dosage_amount_required(self):
        """Rule 4 — ``amount`` is REQUIRED if a dosage entry is included."""
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_METADATA_V1
        # Rule 4 references REQUIRED + amount
        assert "REQUIRED" in PROMPT_METADATA_V1 or "required" in PROMPT_METADATA_V1
        assert "amount" in PROMPT_METADATA_V1

    def test_allows_empty_arrays(self):
        """Rule 1 — every array can be empty []. Critical: chunks of
        type 'caption' / 'section_header' should return all empty
        arrays + confidence 0.0, not fabricate medical data."""
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_METADATA_V1
        # Rule must explicitly allow empty arrays
        assert "empty" in PROMPT_METADATA_V1.lower()
        # Few-shot Example C (section heading → all empty) pins this.
        assert "section heading" in PROMPT_METADATA_V1.lower() or "non-medical" in PROMPT_METADATA_V1.lower()

    def test_carries_few_shot_melarsomine(self):
        """The canonical full-metadata example."""
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_METADATA_V1
        assert "melarsomine" in PROMPT_METADATA_V1
        # Specific dosing details from ESCCAP page 22
        assert "2.5 mg/kg" in PROMPT_METADATA_V1
        # Relation type that should appear
        assert "indicated_for" in PROMPT_METADATA_V1

    def test_stamps_version(self):
        from vetdoc.infrastructure.llm.curator_prompts import (
            CURRENT_METADATA_VERSION,
            PROMPT_METADATA_V1,
        )
        assert "prompt_version" in PROMPT_METADATA_V1
        assert CURRENT_METADATA_VERSION in PROMPT_METADATA_V1

    def test_confidence_required(self):
        from vetdoc.infrastructure.llm.curator_prompts import PROMPT_METADATA_V1
        assert "confidence" in PROMPT_METADATA_V1
