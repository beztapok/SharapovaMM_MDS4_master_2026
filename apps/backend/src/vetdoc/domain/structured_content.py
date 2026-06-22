"""Pydantic schemas for the 6 kinds of structured content extracted from
visual / tabular elements in veterinary textbooks. See
`specs/phase-1-structured-content/spec.md §FR-SC2` for the full design.

Each kind has its own data schema and serialises to JSONB on
`chunks.chunk_metadata.structure`. The chunker uses these schemas to derive
master + children chunks (one master per element, N children per
outcome / step / cell / modifier / differential / effect).

Validation policy (Q-SC4):
- **Tests**: strict — invalid JSON from VLM raises ValidationError. We want
  to surface schema drift early.
- **Production VLM pipeline**: soft — invalid JSON falls back to
  narrative-only chunk (no structure). The fallback lives in the VLM
  client / chunker, not in this module. This module is always strict.
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

StructuredContentKind = Literal[
    "decision_tree",
    "procedure",
    "matrix",
    "conditional_dosing",
    "differential",
    "correlation",
    "life_cycle",
    "geographic_distribution",
]

StructuredContentRole = Literal["master", "child"]


# ───────────────────── decision_tree ─────────────────────


class DTNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(ge=1)
    question: str = Field(min_length=1)
    # Each branch points to either the next node id (int) or a terminal
    # outcome id (str like "A", "B", ...). We do NOT enforce existence
    # here — that's a cross-field invariant checked in chunker._walk_to_outcome.
    yes: int | str
    no: int | str


class DTOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)  # e.g. "A", "B", "C", "D"
    label: str = Field(min_length=1)
    summary: str = Field(min_length=1)


class DecisionTreeData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1)
    root_node_id: int = Field(ge=1)
    nodes: list[DTNode] = Field(min_length=1)
    outcomes: list[DTOutcome] = Field(min_length=1)


# ───────────────────── procedure ─────────────────────


class ProcedureStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=1)
    action: str = Field(min_length=1)
    duration: str | None = None
    notes: str | None = None


class ProcedureData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1)
    preconditions: list[str] = Field(default_factory=list)
    steps: list[ProcedureStep] = Field(min_length=1)
    termination_criteria: list[str] = Field(default_factory=list)


# ───────────────────── matrix ─────────────────────


class MatrixCell(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row: str = Field(min_length=1)
    col: str = Field(min_length=1)
    value: str = Field(min_length=1)
    note: str | None = None


class MatrixData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1)
    row_axis: str = Field(min_length=1)
    col_axis: str = Field(min_length=1)
    cells: list[MatrixCell] = Field(min_length=1)


# ───────────────────── conditional_dosing ─────────────────────


class DosageBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: str = Field(min_length=1)  # string, not float — corpus uses ranges like "10-20"
    unit: str = Field(min_length=1)  # e.g. "mg/kg"
    route: str = Field(min_length=1)  # e.g. "PO", "IV"
    frequency: str = Field(min_length=1)  # e.g. "q12h"


class DosageAdjustment(BaseModel):
    """Partial DosageBase — only the fields the modifier overrides."""

    model_config = ConfigDict(extra="forbid")

    amount: str | None = None
    unit: str | None = None
    route: str | None = None
    frequency: str | None = None


class DosageModifier(BaseModel):
    model_config = ConfigDict(extra="forbid")

    condition: str = Field(min_length=1)  # e.g. "renal_insufficiency", "puppy_under_8_weeks"
    adjustment: DosageAdjustment
    rationale: str | None = None


class ConditionalDosingData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    drug: str = Field(min_length=1)
    # Species MUST be normalized via taxonomy.normalize_species before insertion
    # at the API/enrichment layer — same invariant as Dosage in chunk_metadata.py.
    species: list[str] = Field(min_length=1)
    base_dose: DosageBase
    modifiers: list[DosageModifier] = Field(default_factory=list)


# ───────────────────── differential ─────────────────────


DifferentialLikelihood = Literal["high", "medium", "low", "low-medium", "rare"]


class Differential(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diagnosis: str = Field(min_length=1)
    likelihood: DifferentialLikelihood
    indicators: list[str] = Field(default_factory=list)


class DifferentialData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    presentation: str = Field(min_length=1)  # e.g. "icterus in cat"
    differentials: list[Differential] = Field(min_length=1)
    diagnostic_priority: list[str] = Field(default_factory=list)


# ───────────────────── correlation ─────────────────────


CorrelationDirection = Literal["increase", "decrease", "no_change"]


class CorrelationEffect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parameter: str = Field(min_length=1)  # e.g. "Na", "K", "Na/K_ratio"
    direction: CorrelationDirection | None = None
    threshold: str | None = None  # e.g. "<27"


class CorrelationData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1)
    trigger: str = Field(min_length=1)  # e.g. "Addison's disease"
    effects: list[CorrelationEffect] = Field(min_length=1)


# ───────────────────── life_cycle ─────────────────────


class LifeCycleStage(BaseModel):
    """One stage in a parasite/pathogen life cycle (egg → adult → infective…)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)  # short stable id like "egg", "infective_egg"
    location: str = Field(min_length=1)  # e.g. "environment", "dog_intestine"
    duration: str | None = None  # e.g. "years", "2 weeks"
    description: str | None = None


class LifeCycleTransition(BaseModel):
    """One arrow between stages: who infects whom, by what mechanism."""

    model_config = ConfigDict(extra="forbid")

    # Free-form strings: may reference a stage `id` OR a host name (e.g. "dog",
    # "human"). Validator at the agent layer can be stricter; here we keep it
    # loose so VLM-extracted text isn't rejected for typos.
    from_stage: str = Field(min_length=1)
    to_stage: str = Field(min_length=1)
    mechanism: str = Field(min_length=1)  # e.g. "ingestion", "transplacental", "predation"
    notes: str | None = None


class LifeCycleData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organism: str = Field(min_length=1)  # e.g. "Toxocara canis"
    primary_host: str | None = None  # the definitive host (e.g. "dog")
    hosts: list[str] = Field(default_factory=list)  # all hosts incl. intermediate
    # Zoonotic = can infect humans. Important enough to be a top-level flag so
    # Phase 2 agent can answer "is X zoonotic?" with one structured lookup
    # instead of scanning transitions.
    zoonotic: bool = False
    stages: list[LifeCycleStage] = Field(min_length=1)
    transitions: list[LifeCycleTransition] = Field(min_length=1)


# ───────────────────── geographic_distribution ─────────────────────


GeoPrevalence = Literal[
    "high", "medium", "low", "endemic", "sporadic", "absent"
]


class GeoVariant(BaseModel):
    """One strain / variant of an organism + the regions where it's present."""

    model_config = ConfigDict(extra="forbid")

    # e.g. "sheep strain", "pig strain", "G6 genotype", or just "primary"
    # when the organism has no relevant strain distinction.
    name: str = Field(min_length=1)
    prevalence: GeoPrevalence
    # Free-form country/region names. Phase 2 agent does fuzzy match on
    # query → area string; canonical normalization (ISO codes etc) is out
    # of scope here — VLM extracts whatever the legend says.
    areas: list[str] = Field(min_length=1)


class GeographicDistributionData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Canonical scientific name of the entity (organism, pathogen, drug
    # restriction etc) whose distribution is mapped.
    organism: str = Field(min_length=1)
    # Geographic scope shown on the map. Free text — "Europe",
    # "Worldwide", "Mediterranean basin", "United States".
    scope: str = Field(min_length=1)
    variants: list[GeoVariant] = Field(min_length=1)
    # Optional human-readable explanation of legend codes when prevalence
    # alone doesn't capture it (e.g. "shaded areas represent active
    # transmission since 2010").
    legend_notes: str | None = None


# ───────────────────── discriminated union wrapper ─────────────────────


class DecisionTreeStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["decision_tree"]
    data: DecisionTreeData


class ProcedureStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["procedure"]
    data: ProcedureData


class MatrixStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["matrix"]
    data: MatrixData


class ConditionalDosingStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["conditional_dosing"]
    data: ConditionalDosingData


class DifferentialStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["differential"]
    data: DifferentialData


class CorrelationStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["correlation"]
    data: CorrelationData


class LifeCycleStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["life_cycle"]
    data: LifeCycleData


class GeographicDistributionStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["geographic_distribution"]
    data: GeographicDistributionData


StructuredContent = Annotated[
    Union[
        DecisionTreeStructure,
        ProcedureStructure,
        MatrixStructure,
        ConditionalDosingStructure,
        DifferentialStructure,
        CorrelationStructure,
        LifeCycleStructure,
        GeographicDistributionStructure,
    ],
    Field(discriminator="kind"),
]


def parse_structured_content(raw: dict) -> StructuredContent:
    """Strict parse of a raw dict (e.g. from VLM JSON output) into the
    discriminated union. Raises ValidationError on schema mismatch.

    Soft fallback (return None on failure) lives in the VLM client wrapper;
    this function is always strict so unit tests catch drift immediately.
    """
    # Pydantic's discriminated-union parsing needs us to wrap in a small
    # adapter; we use TypeAdapter for clarity.
    from pydantic import TypeAdapter

    return TypeAdapter(StructuredContent).validate_python(raw)
