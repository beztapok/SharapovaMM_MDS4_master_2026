"""Phase 4 Sprint 1 — Auto-tagger normalization tests.

Verifies that:
  1. ``parse_extraction()`` applies ``normalize_drug()`` to every drug
     name_en (and every relation endpoint where from_type/to_type == 'drug')
     so the LLM output lands in chunk_metadata with canonical names.
  2. Same for ``normalize_condition()``.
  3. ``PROMPT_TEMPLATE`` includes KNOWN_DRUGS + KNOWN_CONDITIONS lists
     so the LLM is nudged toward canonical names at extraction time.

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-3, §FR-4.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §8 Sprint 1 step 1-3.
"""

from __future__ import annotations

import json

from vetdoc.domain.taxonomy import (
    CONDITION_ALIASES,
    DRUG_ALIASES,
)
from vetdoc_agent.application.auto_tag_relations import (
    KNOWN_CONDITIONS,
    KNOWN_DRUGS,
    PROMPT_TEMPLATE,
    build_prompt,
    parse_extraction,
)


# ── Prompt extension ────────────────────────────────────────────────────────


class TestPromptIncludesKnownLists:
    def test_known_drugs_constant_matches_canonical_drug_set(self):
        canonicals = sorted(set(DRUG_ALIASES.values()))
        assert KNOWN_DRUGS == canonicals

    def test_known_conditions_constant_matches_canonical_condition_set(self):
        canonicals = sorted(set(CONDITION_ALIASES.values()))
        assert KNOWN_CONDITIONS == canonicals

    def test_prompt_template_contains_known_drugs_section(self):
        # Sentinel — section header must exist; LLM relies on it.
        assert "KNOWN_DRUGS" in PROMPT_TEMPLATE
        assert "prefer" in PROMPT_TEMPLATE.lower()

    def test_prompt_template_contains_known_conditions_section(self):
        assert "KNOWN_CONDITIONS" in PROMPT_TEMPLATE

    def test_build_prompt_renders_known_drugs(self):
        prompt = build_prompt("amoxicillin 10 mg/kg")
        # Pick a stable canonical that's almost certainly in the seed.
        assert "amoxicillin" in prompt
        # KNOWN_DRUGS section must list canonicals (no variants in the
        # rendered list itself — variants only live as keys in the alias
        # dict). The prompt teaching example may quote a variant ("Amoxil")
        # but it lives in instruction text, not the list, so we check the
        # rendered list count instead.
        known_section = prompt.split("KNOWN_DRUGS")[1].split("KNOWN_CONDITIONS")[0]
        # The teaching example sentence ends with ")" then "\n  " before
        # the list. Verify the rendered list contains canonical drugs.
        list_part = known_section.split("\n  ", 1)[1]
        assert "amoxicillin" in list_part
        assert "metronidazole" in list_part

    def test_build_prompt_renders_known_conditions(self):
        prompt = build_prompt("treat UTI in dogs")
        assert "urinary tract infection" in prompt


# ── Normalize on parse: drugs ───────────────────────────────────────────────


class TestParseExtractionNormalizesDrugs:
    def test_british_spelling_collapsed_to_canonical(self):
        raw = json.dumps({
            "drugs": [{
                "name_en": "Amoxycillin", "category": "antibiotic",
                "mentioned_as": "dosage",
            }],
            "conditions": [],
            "relations": [],
        })
        out, _warnings = parse_extraction(raw)
        assert len(out["drugs"]) == 1
        assert out["drugs"][0]["name_en"] == "amoxicillin"

    def test_brand_name_collapsed_to_generic(self):
        raw = json.dumps({
            "drugs": [{
                "name_en": "Flagyl", "category": "antibiotic",
                "mentioned_as": "indication",
            }],
            "conditions": [],
            "relations": [],
        })
        out, _ = parse_extraction(raw)
        assert out["drugs"][0]["name_en"] == "metronidazole"

    def test_unknown_drug_passthrough_lowercased(self):
        """Unknown drugs must NOT be dropped — they're future alias candidates
        for Sprint 5 taxonomy auto-suggest."""
        raw = json.dumps({
            "drugs": [{
                "name_en": "ZyrtecVet", "category": "other",
                "mentioned_as": "indication",
            }],
            "conditions": [],
            "relations": [],
        })
        out, _ = parse_extraction(raw)
        assert len(out["drugs"]) == 1
        assert out["drugs"][0]["name_en"] == "zyrtecvet"

    def test_canonical_drug_remains_canonical(self):
        raw = json.dumps({
            "drugs": [{
                "name_en": "amoxicillin", "category": "antibiotic",
                "mentioned_as": "dosage",
            }],
            "conditions": [],
            "relations": [],
        })
        out, _ = parse_extraction(raw)
        assert out["drugs"][0]["name_en"] == "amoxicillin"


# ── Normalize on parse: conditions ──────────────────────────────────────────


class TestParseExtractionNormalizesConditions:
    def test_uti_alias_to_canonical(self):
        raw = json.dumps({
            "drugs": [],
            "conditions": [{"name_en": "UTI", "role": "indication"}],
            "relations": [],
        })
        out, _ = parse_extraction(raw)
        assert out["conditions"][0]["name_en"] == "urinary tract infection"

    def test_heartworm_to_dirofilariasis(self):
        raw = json.dumps({
            "drugs": [],
            "conditions": [{"name_en": "heartworm disease", "role": "indication"}],
            "relations": [],
        })
        out, _ = parse_extraction(raw)
        assert out["conditions"][0]["name_en"] == "dirofilariasis"

    def test_unknown_condition_passthrough_lowercased(self):
        raw = json.dumps({
            "drugs": [],
            "conditions": [{"name_en": "Mysterious Tropical Fever", "role": "indication"}],
            "relations": [],
        })
        out, _ = parse_extraction(raw)
        assert len(out["conditions"]) == 1
        assert out["conditions"][0]["name_en"] == "mysterious tropical fever"


# ── Normalize on parse: relation endpoints ──────────────────────────────────


class TestParseExtractionNormalizesRelationEndpoints:
    def test_drug_endpoint_normalized_on_from_side(self):
        raw = json.dumps({
            "drugs": [{
                "name_en": "Amoxycillin", "category": "antibiotic",
                "mentioned_as": "indication",
            }],
            "conditions": [{"name_en": "UTI", "role": "indication"}],
            "relations": [{
                "from_type": "drug", "from_value": "Amoxycillin",
                "relation": "indicated_for",
                "to_type": "condition", "to_value": "UTI",
                "context": "for treatment of UTI",
            }],
        })
        out, _ = parse_extraction(raw)
        assert len(out["relations"]) == 1
        rel = out["relations"][0]
        assert rel["from_value"] == "amoxicillin"
        assert rel["to_value"] == "urinary tract infection"

    def test_drug_endpoint_normalized_on_to_side(self):
        raw = json.dumps({
            "drugs": [{
                "name_en": "metronidazole", "category": "antibiotic",
                "mentioned_as": "interaction",
            }],
            "conditions": [],
            "relations": [{
                "from_type": "drug", "from_value": "Flagyl",
                "relation": "interacts_with",
                "to_type": "drug", "to_value": "amoxicillin",
                "context": None,
            }],
        })
        out, _ = parse_extraction(raw)
        rel = out["relations"][0]
        assert rel["from_value"] == "metronidazole"
        assert rel["to_value"] == "amoxicillin"

    def test_species_endpoint_unchanged_by_drug_normalize(self):
        """Species endpoints have their own normalization (taxonomy.normalize_species);
        the drug/condition normalize_* must NOT mangle species values."""
        raw = json.dumps({
            "drugs": [{
                "name_en": "Amoxycillin", "category": "antibiotic",
                "mentioned_as": "dosage",
            }],
            "conditions": [],
            "relations": [{
                "from_type": "drug", "from_value": "Amoxycillin",
                "relation": "dosed_for_species",
                "to_type": "species", "to_value": "dog",
                "context": "10 mg/kg PO",
            }],
        })
        out, _ = parse_extraction(raw)
        rel = out["relations"][0]
        assert rel["from_value"] == "amoxicillin"
        # Species side stays as-is — build_graph normalizes via VALID_SPECIES.
        assert rel["to_value"] == "dog"


# ── Cross-cutting ───────────────────────────────────────────────────────────


def test_normalize_preserves_other_fields_on_drug():
    raw = json.dumps({
        "drugs": [{
            "name_en": "Amoxycillin",
            "name_uk": "амоксицилін",
            "category": "antibiotic",
            "mentioned_as": "dosage",
        }],
        "conditions": [],
        "relations": [],
    })
    out, _ = parse_extraction(raw)
    drug = out["drugs"][0]
    assert drug["name_en"] == "amoxicillin"
    assert drug["name_uk"] == "амоксицилін"
    assert drug["category"] == "antibiotic"
    assert drug["mentioned_as"] == "dosage"


def test_normalize_preserves_other_fields_on_condition():
    raw = json.dumps({
        "drugs": [],
        "conditions": [{
            "name_en": "UTI",
            "name_uk": "інфекція сечовивідних шляхів",
            "icd_vet": "N39.0",
            "role": "indication",
        }],
        "relations": [],
    })
    out, _ = parse_extraction(raw)
    cond = out["conditions"][0]
    assert cond["name_en"] == "urinary tract infection"
    assert cond["name_uk"] == "інфекція сечовивідних шляхів"
    assert cond["icd_vet"] == "N39.0"
    assert cond["role"] == "indication"
