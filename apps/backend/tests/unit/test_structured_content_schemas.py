"""Strict-validation tests for the 6 structured-content kinds.

Sprint 0 of specs/phase-1-structured-content. Each kind has:
  1. A happy-path test on a realistic veterinary fixture
  2. A schema-violation test (missing required field, wrong type)
  3. A minimal-valid test (only required fields)

We additionally cover the discriminated-union dispatch and a corrupted-kind
fallback expectation (raises, not returns None — strict policy per Q-SC4).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from vetdoc.domain.structured_content import (
    ConditionalDosingData,
    CorrelationData,
    DecisionTreeData,
    DifferentialData,
    GeographicDistributionData,
    LifeCycleData,
    MatrixData,
    ProcedureData,
    parse_structured_content,
)


# ───────────────────── decision_tree ─────────────────────


def test_decision_tree_happy_path_deworming():
    """The real-world dermatomycosis deworming flowchart (4 outcomes)."""
    data = {
        "topic": "Canine deworming based on exposure",
        "root_node_id": 1,
        "nodes": [
            {"id": 1, "question": "Lives indoors only or no direct contact?", "yes": "A", "no": 2},
            {"id": 2, "question": "Goes outdoors with direct contact?", "yes": 3, "no": "A"},
            {"id": 3, "question": "Eats prey or hunts without supervision?", "yes": "C", "no": 4},
            {"id": 4, "question": "Eats snails/raw meat?", "yes": "C", "no": "B"},
            {"id": 5, "question": "Lives in Echinococcus area + hunts?", "yes": "D", "no": "C"},
        ],
        "outcomes": [
            {"id": "A", "label": "Group A", "summary": "1-2 times/year roundworms"},
            {"id": "B", "label": "Group B", "summary": "4 times/year roundworms"},
            {"id": "C", "label": "Group C", "summary": "4-12 times/year + tapeworms"},
            {"id": "D", "label": "Group D", "summary": "Monthly tapeworms"},
        ],
    }
    parsed = DecisionTreeData.model_validate(data)
    assert len(parsed.outcomes) == 4
    assert parsed.outcomes[3].id == "D"


def test_decision_tree_rejects_empty_outcomes():
    data = {
        "topic": "x", "root_node_id": 1,
        "nodes": [{"id": 1, "question": "?", "yes": "A", "no": "A"}],
        "outcomes": [],  # min_length=1 violated
    }
    with pytest.raises(ValidationError):
        DecisionTreeData.model_validate(data)


def test_decision_tree_minimal_valid():
    data = {
        "topic": "trivial",
        "root_node_id": 1,
        "nodes": [{"id": 1, "question": "Yes?", "yes": "A", "no": "B"}],
        "outcomes": [
            {"id": "A", "label": "A", "summary": "Go A"},
            {"id": "B", "label": "B", "summary": "Go B"},
        ],
    }
    parsed = DecisionTreeData.model_validate(data)
    assert parsed.nodes[0].yes == "A"


def test_decision_tree_rejects_extra_field():
    data = {
        "topic": "x", "root_node_id": 1,
        "nodes": [{"id": 1, "question": "?", "yes": "A", "no": "A", "BOGUS": "field"}],
        "outcomes": [{"id": "A", "label": "A", "summary": "go"}],
    }
    with pytest.raises(ValidationError):
        DecisionTreeData.model_validate(data)


# ───────────────────── procedure ─────────────────────


def test_procedure_happy_path_cpr():
    data = {
        "topic": "CPR protocol for cats",
        "preconditions": ["unconscious", "no pulse"],
        "steps": [
            {"index": 1, "action": "Confirm cardiac arrest", "duration": "10s"},
            {"index": 2, "action": "Start chest compressions", "duration": "2 min"},
            {"index": 3, "action": "Establish airway"},
        ],
        "termination_criteria": ["ROSC", "20 min without response"],
    }
    parsed = ProcedureData.model_validate(data)
    assert parsed.steps[2].duration is None
    assert len(parsed.steps) == 3


def test_procedure_rejects_no_steps():
    data = {"topic": "x", "steps": [], "preconditions": [], "termination_criteria": []}
    with pytest.raises(ValidationError):
        ProcedureData.model_validate(data)


def test_procedure_minimal_valid():
    data = {"topic": "x", "steps": [{"index": 1, "action": "do it"}]}
    parsed = ProcedureData.model_validate(data)
    assert parsed.preconditions == []
    assert parsed.termination_criteria == []


# ───────────────────── matrix ─────────────────────


def test_matrix_happy_path_drug_interactions():
    data = {
        "topic": "Drug-drug interactions for common vet drugs",
        "row_axis": "Drug A",
        "col_axis": "Drug B",
        "cells": [
            {"row": "amoxicillin", "col": "metronidazole", "value": "safe"},
            {"row": "ketoconazole", "col": "warfarin", "value": "contraindicated",
             "note": "potentiates anticoagulant"},
        ],
    }
    parsed = MatrixData.model_validate(data)
    assert parsed.cells[1].note == "potentiates anticoagulant"


def test_matrix_rejects_no_cells():
    data = {"topic": "x", "row_axis": "r", "col_axis": "c", "cells": []}
    with pytest.raises(ValidationError):
        MatrixData.model_validate(data)


def test_matrix_minimal_valid():
    data = {
        "topic": "x", "row_axis": "r", "col_axis": "c",
        "cells": [{"row": "a", "col": "b", "value": "ok"}],
    }
    parsed = MatrixData.model_validate(data)
    assert parsed.cells[0].note is None


# ───────────────────── conditional_dosing ─────────────────────


def test_conditional_dosing_happy_path_metronidazole():
    data = {
        "drug": "metronidazole",
        "species": ["cat", "dog"],
        "base_dose": {"amount": "15", "unit": "mg/kg", "route": "PO", "frequency": "q12h"},
        "modifiers": [
            {"condition": "renal_insufficiency",
             "adjustment": {"amount": "7.5", "unit": "mg/kg"},
             "rationale": "reduced clearance"},
            {"condition": "puppy_under_8_weeks",
             "adjustment": {"frequency": "q24h"}},
        ],
    }
    parsed = ConditionalDosingData.model_validate(data)
    assert len(parsed.modifiers) == 2
    assert parsed.modifiers[0].adjustment.amount == "7.5"
    assert parsed.modifiers[1].adjustment.amount is None


def test_conditional_dosing_rejects_empty_species():
    data = {
        "drug": "x", "species": [],
        "base_dose": {"amount": "1", "unit": "mg", "route": "PO", "frequency": "q12h"},
    }
    with pytest.raises(ValidationError):
        ConditionalDosingData.model_validate(data)


def test_conditional_dosing_minimal_no_modifiers():
    data = {
        "drug": "amoxicillin", "species": ["cat"],
        "base_dose": {"amount": "10-20", "unit": "mg/kg", "route": "PO", "frequency": "q8-12h"},
    }
    parsed = ConditionalDosingData.model_validate(data)
    assert parsed.modifiers == []


def test_conditional_dosing_amount_is_string_not_float():
    """Corpus uses ranges like '10-20' — amount must accept strings."""
    data = {
        "drug": "x", "species": ["cat"],
        "base_dose": {"amount": "10-20", "unit": "mg/kg", "route": "PO", "frequency": "q12h"},
    }
    parsed = ConditionalDosingData.model_validate(data)
    assert parsed.base_dose.amount == "10-20"


# ───────────────────── differential ─────────────────────


def test_differential_happy_path_icterus_cat():
    data = {
        "presentation": "icterus in cat",
        "differentials": [
            {"diagnosis": "hepatic lipidosis", "likelihood": "high",
             "indicators": ["obesity", "anorexia"]},
            {"diagnosis": "FIP", "likelihood": "medium",
             "indicators": ["young age", "ascites"]},
            {"diagnosis": "cholangitis", "likelihood": "medium"},
            {"diagnosis": "biliary obstruction", "likelihood": "low-medium"},
        ],
        "diagnostic_priority": ["bile acids", "ultrasound", "biopsy"],
    }
    parsed = DifferentialData.model_validate(data)
    assert parsed.differentials[2].indicators == []
    assert parsed.differentials[3].likelihood == "low-medium"


def test_differential_rejects_unknown_likelihood():
    data = {
        "presentation": "x",
        "differentials": [{"diagnosis": "y", "likelihood": "certainly"}],  # not in enum
    }
    with pytest.raises(ValidationError):
        DifferentialData.model_validate(data)


def test_differential_minimal_valid():
    data = {
        "presentation": "x",
        "differentials": [{"diagnosis": "y", "likelihood": "rare"}],
    }
    parsed = DifferentialData.model_validate(data)
    assert parsed.diagnostic_priority == []


# ───────────────────── correlation ─────────────────────


def test_correlation_happy_path_addison():
    data = {
        "topic": "Hypoadrenocorticism electrolyte changes",
        "trigger": "Addison's disease",
        "effects": [
            {"parameter": "Na", "direction": "decrease"},
            {"parameter": "K", "direction": "increase"},
            {"parameter": "BUN", "direction": "increase"},
            {"parameter": "Na/K_ratio", "threshold": "<27"},
        ],
    }
    parsed = CorrelationData.model_validate(data)
    assert parsed.effects[3].direction is None
    assert parsed.effects[3].threshold == "<27"


def test_correlation_rejects_invalid_direction():
    data = {
        "topic": "x", "trigger": "y",
        "effects": [{"parameter": "Na", "direction": "DROPS"}],  # not in enum
    }
    with pytest.raises(ValidationError):
        CorrelationData.model_validate(data)


def test_correlation_minimal_valid():
    data = {
        "topic": "x", "trigger": "y",
        "effects": [{"parameter": "Na"}],  # both direction and threshold optional
    }
    parsed = CorrelationData.model_validate(data)
    assert parsed.effects[0].direction is None


# ───────────────────── life_cycle ─────────────────────


def test_life_cycle_happy_path_toxocara_canis():
    """The real-world case: Toxocara canis life cycle (4 stages + transmissions
    + zoonotic flag) — the exact diagram that triggered adding this 7th kind."""
    data = {
        "organism": "Toxocara canis",
        "primary_host": "dog",
        "hosts": ["dog", "small_mammals", "human"],
        "zoonotic": True,
        "stages": [
            {"id": "egg", "location": "environment", "duration": "years"},
            {"id": "infective_egg", "location": "small_mammal"},
            {"id": "adult", "location": "dog_intestine"},
            {"id": "transplacental", "location": "puppy",
             "description": "passes from dam to fetus or via milk"},
        ],
        "transitions": [
            {"from_stage": "egg", "to_stage": "small_mammal",
             "mechanism": "ingestion"},
            {"from_stage": "small_mammal", "to_stage": "dog",
             "mechanism": "predation"},
            {"from_stage": "adult", "to_stage": "puppy",
             "mechanism": "transplacental"},
            {"from_stage": "egg", "to_stage": "human",
             "mechanism": "fecal-oral",
             "notes": "zoonotic — humans get infected via contaminated eggs"},
        ],
    }
    parsed = LifeCycleData.model_validate(data)
    assert parsed.organism == "Toxocara canis"
    assert parsed.zoonotic is True
    assert len(parsed.stages) == 4
    assert len(parsed.transitions) == 4


def test_life_cycle_minimal_valid():
    """Minimum required: organism + 1 stage + 1 transition."""
    data = {
        "organism": "x",
        "stages": [{"id": "egg", "location": "env"}],
        "transitions": [
            {"from_stage": "egg", "to_stage": "host", "mechanism": "ingestion"}
        ],
    }
    parsed = LifeCycleData.model_validate(data)
    assert parsed.hosts == []
    assert parsed.zoonotic is False
    assert parsed.primary_host is None


def test_life_cycle_rejects_empty_stages():
    data = {
        "organism": "x",
        "stages": [],  # min_length=1 violated
        "transitions": [
            {"from_stage": "a", "to_stage": "b", "mechanism": "ingestion"}
        ],
    }
    with pytest.raises(ValidationError):
        LifeCycleData.model_validate(data)


def test_life_cycle_rejects_empty_transitions():
    data = {
        "organism": "x",
        "stages": [{"id": "egg", "location": "env"}],
        "transitions": [],  # min_length=1 violated
    }
    with pytest.raises(ValidationError):
        LifeCycleData.model_validate(data)


def test_life_cycle_rejects_extra_field():
    """extra='forbid' guards against VLM schema drift — e.g. an extra
    `genus` field would silently corrupt parsed data without this check."""
    data = {
        "organism": "x",
        "stages": [{"id": "egg", "location": "env"}],
        "transitions": [
            {"from_stage": "a", "to_stage": "b", "mechanism": "ingestion"}
        ],
        "GENUS": "Toxocara",  # not in schema
    }
    with pytest.raises(ValidationError):
        LifeCycleData.model_validate(data)


def test_parse_structured_content_routes_to_life_cycle():
    raw = {
        "kind": "life_cycle",
        "data": {
            "organism": "Echinococcus multilocularis",
            "stages": [{"id": "egg", "location": "env"}],
            "transitions": [
                {"from_stage": "egg", "to_stage": "rodent", "mechanism": "ingestion"}
            ],
        },
    }
    parsed = parse_structured_content(raw)
    assert parsed.kind == "life_cycle"
    assert parsed.data.organism == "Echinococcus multilocularis"


# ───────────────────── geographic_distribution ─────────────────────


def test_geo_dist_happy_path_echinococcus_europe():
    """The real-world ESCCAP map: E. granulosus, 2 strains, Europe."""
    data = {
        "organism": "Echinococcus granulosus",
        "scope": "Europe",
        "variants": [
            {"name": "sheep strain", "prevalence": "high",
             "areas": ["Spain", "Portugal", "Italy", "France (south)",
                       "Greece", "Turkey", "Balkans", "Romania",
                       "Bulgaria", "Ukraine", "Wales"]},
            {"name": "pig strain", "prevalence": "high",
             "areas": ["Finland", "Russia (north)", "Baltic states",
                       "Poland (north)", "Northern Germany",
                       "Spain (north-west)"]},
        ],
        "legend_notes": "Variants represent strains with distinct intermediate hosts",
    }
    parsed = GeographicDistributionData.model_validate(data)
    assert parsed.organism == "Echinococcus granulosus"
    assert parsed.scope == "Europe"
    assert len(parsed.variants) == 2
    assert parsed.variants[0].prevalence == "high"
    assert "Italy" in parsed.variants[0].areas


def test_geo_dist_minimal_valid():
    """Bare minimum: organism + scope + 1 variant with 1 area."""
    data = {
        "organism": "X",
        "scope": "Europe",
        "variants": [{"name": "primary", "prevalence": "endemic",
                      "areas": ["France"]}],
    }
    parsed = GeographicDistributionData.model_validate(data)
    assert parsed.legend_notes is None


def test_geo_dist_rejects_empty_variants():
    data = {"organism": "X", "scope": "Europe", "variants": []}
    with pytest.raises(ValidationError):
        GeographicDistributionData.model_validate(data)


def test_geo_dist_rejects_empty_areas_in_variant():
    data = {
        "organism": "X", "scope": "Europe",
        "variants": [{"name": "primary", "prevalence": "high", "areas": []}],
    }
    with pytest.raises(ValidationError):
        GeographicDistributionData.model_validate(data)


def test_geo_dist_rejects_invalid_prevalence():
    data = {
        "organism": "X", "scope": "Europe",
        "variants": [{"name": "primary", "prevalence": "very_high",  # not in enum
                      "areas": ["A"]}],
    }
    with pytest.raises(ValidationError):
        GeographicDistributionData.model_validate(data)


def test_geo_dist_rejects_extra_field():
    data = {
        "organism": "X", "scope": "Europe",
        "variants": [{"name": "primary", "prevalence": "high",
                      "areas": ["A"]}],
        "year": 2024,  # not in schema
    }
    with pytest.raises(ValidationError):
        GeographicDistributionData.model_validate(data)


def test_parse_structured_content_routes_to_geo_dist():
    raw = {
        "kind": "geographic_distribution",
        "data": {
            "organism": "Dirofilaria immitis",
            "scope": "United States",
            "variants": [{"name": "primary", "prevalence": "endemic",
                          "areas": ["Texas", "Louisiana", "Florida"]}],
        },
    }
    parsed = parse_structured_content(raw)
    assert parsed.kind == "geographic_distribution"
    assert parsed.data.organism == "Dirofilaria immitis"


# ───────────────────── discriminated union dispatch ─────────────────────


def test_parse_structured_content_dispatches_by_kind():
    raw = {
        "kind": "decision_tree",
        "data": {
            "topic": "x", "root_node_id": 1,
            "nodes": [{"id": 1, "question": "?", "yes": "A", "no": "A"}],
            "outcomes": [{"id": "A", "label": "A", "summary": "go"}],
        },
    }
    parsed = parse_structured_content(raw)
    assert parsed.kind == "decision_tree"
    # mypy/static guarantee: parsed.data is DecisionTreeData
    assert parsed.data.outcomes[0].id == "A"


def test_parse_structured_content_rejects_unknown_kind():
    raw = {"kind": "anatomical_diagram", "data": {}}  # not in the 6 kinds
    with pytest.raises(ValidationError):
        parse_structured_content(raw)


def test_parse_structured_content_routes_to_matrix():
    raw = {
        "kind": "matrix",
        "data": {
            "topic": "x", "row_axis": "r", "col_axis": "c",
            "cells": [{"row": "a", "col": "b", "value": "ok"}],
        },
    }
    parsed = parse_structured_content(raw)
    assert parsed.kind == "matrix"
    assert parsed.data.cells[0].value == "ok"


def test_parse_structured_content_propagates_inner_validation_error():
    """A correctly-shaped wrapper but malformed inner data still raises —
    we don't want VLM noise to slip through with garbage structure."""
    raw = {
        "kind": "procedure",
        "data": {"topic": "x", "steps": []},  # min_length=1 violation
    }
    with pytest.raises(ValidationError):
        parse_structured_content(raw)
