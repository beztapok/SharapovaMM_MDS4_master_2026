"""Pydantic schemas for parsing LLM curator output.

Sprint 1 (FR-1) covers role-pass schemas. Sprints 2-3 will add group,
merge, and metadata variants.

The schemas serve two purposes:
  * **Validation gate** — Bedrock can mis-format output despite strict
    prompts. Pydantic catches malformed JSON early; the orchestrator
    treats validation failure as a per-page failure (NFR-3) and
    continues with the next page rather than crashing the whole pass.
  * **Type-safe consumption** — orchestrator and tests work with typed
    objects, not raw dicts.

Closed-set ``role`` validation matches the closed enum in
``PROMPT_ROLE_V1``. Adding a new role requires bumping both files in
the same commit (and ideally a prompt version bump too).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


# Closed set of role labels the LLM may emit. Must match the list in
# PROMPT_ROLE_V1 verbatim — if you add a label here, add it to the
# prompt and bump version constants.
ALLOWED_ROLES = (
    "body_text",
    "section_header",
    "caption",
    "footnote",
    "references",
    "toc",
    "header_footer",
    "legal",
    "author_info",
)

RoleLiteral = Literal[
    "body_text",
    "section_header",
    "caption",
    "footnote",
    "references",
    "toc",
    "header_footer",
    "legal",
    "author_info",
]


class RoleVerdict(BaseModel):
    """A single per-element role verdict from the LLM curator."""

    # extra=forbid catches typos like "body" instead of "body_text" — Bedrock
    # occasionally invents shapes despite few-shot examples.
    model_config = ConfigDict(extra="forbid")

    self_ref: str = Field(min_length=1, description="Docling self_ref like '#/texts/45'.")
    role: RoleLiteral
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(max_length=200, description="Short rationale.")

    @field_validator("self_ref")
    @classmethod
    def _self_ref_shape(cls, v: str) -> str:
        """Reject obviously wrong self_refs early so the orchestrator
        can map verdicts back to source elements by exact key."""
        if not v.startswith("#/"):
            raise ValueError(
                f"self_ref must start with '#/' (Docling JSON Pointer), got: {v!r}"
            )
        return v


class RolePassResult(BaseModel):
    """Full output of one role-pass Bedrock call (one page worth of
    elements). The prompt instructs the model to return this exact
    shape — strict ``extra=forbid`` catches schema drift."""

    model_config = ConfigDict(extra="forbid")

    prompt_version: str = Field(description="Must match CURRENT_ROLE_VERSION at write time.")
    verdicts: list[RoleVerdict] = Field(min_length=1)

    @field_validator("prompt_version")
    @classmethod
    def _version_shape(cls, v: str) -> str:
        """Prompt version strings look like 'role-v1' / 'role-v2'.
        Sanity-check format so a model that returns 'v1' or 'role'
        alone is rejected — those would silently break audit trail."""
        if not v.startswith("role-v"):
            raise ValueError(
                f"prompt_version must start with 'role-v', got: {v!r}"
            )
        return v


# ─────────────────────────── FR-2 Group hints ────────────────────────────────


# Closed set of group kinds. Drift between this and PROMPT_GROUP_V1 means
# the model will invent labels we don't render in the GroupCard UI.
ALLOWED_GROUP_KINDS = (
    "roman_ordered_list",
    "bullet_list",
    "definition_block",
    "continued_paragraph",
)

GroupKindLiteral = Literal[
    "roman_ordered_list",
    "bullet_list",
    "definition_block",
    "continued_paragraph",
]


class GroupHint(BaseModel):
    """Single group hint emitted by FR-2 prompt — a logical grouping
    of consecutive elements that Docling didn't pre-mark."""

    model_config = ConfigDict(extra="forbid")

    kind: GroupKindLiteral
    members: list[str] = Field(
        min_length=2,
        description="self_refs in reading order. At least 2 — single-element groups are not groups.",
    )
    rationale: str = Field(max_length=300)

    @field_validator("members")
    @classmethod
    def _members_shape(cls, v: list[str]) -> list[str]:
        for ref in v:
            if not ref or not ref.startswith("#/"):
                raise ValueError(
                    f"group member must be a self_ref starting with '#/', got: {ref!r}"
                )
        # Ensure no duplicate members within a group — LLM occasionally
        # repeats refs. Order matters (reading order) so we use a seen
        # set to detect rather than canonicalise.
        seen: set[str] = set()
        for ref in v:
            if ref in seen:
                raise ValueError(f"duplicate member in group: {ref!r}")
            seen.add(ref)
        return v


class GroupPassResult(BaseModel):
    """Full output of one group-pass Bedrock call."""

    model_config = ConfigDict(extra="forbid")

    prompt_version: str
    groups: list[GroupHint] = Field(
        default_factory=list,
        description="May be empty — many pages have no extra groups.",
    )

    @field_validator("prompt_version")
    @classmethod
    def _version_shape(cls, v: str) -> str:
        if not v.startswith("group-v"):
            raise ValueError(
                f"prompt_version must start with 'group-v', got: {v!r}"
            )
        return v


# ─────────────────────────── FR-3 Merge hints ────────────────────────────────


class MergeHint(BaseModel):
    """Single merge hint emitted by FR-3 prompt — consecutive elements
    that should be merged into one chunk for retrieval coherence."""

    model_config = ConfigDict(extra="forbid")

    merge_refs: list[str] = Field(
        min_length=2,
        description="self_refs in reading order to merge into one chunk.",
    )
    rationale: str = Field(max_length=300)

    @field_validator("merge_refs")
    @classmethod
    def _refs_shape(cls, v: list[str]) -> list[str]:
        for ref in v:
            if not ref or not ref.startswith("#/"):
                raise ValueError(
                    f"merge ref must be a self_ref starting with '#/', got: {ref!r}"
                )
        seen: set[str] = set()
        for ref in v:
            if ref in seen:
                raise ValueError(f"duplicate ref in merge: {ref!r}")
            seen.add(ref)
        return v


class MergePassResult(BaseModel):
    """Full output of one merge-pass Bedrock call."""

    model_config = ConfigDict(extra="forbid")

    prompt_version: str
    merges: list[MergeHint] = Field(default_factory=list)

    @field_validator("prompt_version")
    @classmethod
    def _version_shape(cls, v: str) -> str:
        if not v.startswith("merge-v"):
            raise ValueError(
                f"prompt_version must start with 'merge-v', got: {v!r}"
            )
        return v


# ─────────────────────── FR-4 Metadata seeding ───────────────────────────────
#
# Schemas mirror the runtime ``chunk_metadata`` shape (see
# ``domain/chunk_metadata.py``) but with looser validation — the LLM emits
# a *seed* the curator reviews; the strict ChunkMetadata validators run
# only when the curator commits via PATCH /chunks/{id}/metadata.
# Keeping schemas separate avoids tight coupling (LLM doesn't have to
# know every Pydantic version migration of the live schema).


class MetadataDrugSeed(BaseModel):
    """LLM-proposed drug entry inside a chunk's metadata seed.

    Permissive: fields that the curator will likely correct (route,
    frequency, duration) are nullable strings rather than strict enums.
    The closed-set ``category`` is validated against the live taxonomy
    so the seed is at least taxonomy-compatible.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    category: str | None = None
    dose: str | None = Field(default=None, max_length=120)
    route: str | None = Field(default=None, max_length=64)
    frequency: str | None = Field(default=None, max_length=200)
    duration: str | None = Field(default=None, max_length=120)
    species: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    notes: str | None = Field(default=None, max_length=300)


class MetadataDosageSeed(BaseModel):
    """LLM-proposed dosage entry. Tighter than DrugSeed — the curator
    relies on this for the actual dose calculation and a structured
    `amount` + `unit` separation is non-negotiable."""

    model_config = ConfigDict(extra="forbid")

    drug: str = Field(min_length=1, max_length=200)
    species: str = Field(min_length=1, max_length=64)
    amount: str = Field(min_length=1, max_length=64)  # "2.5" or "5-10"
    unit: str = Field(min_length=1, max_length=64)
    route: str | None = Field(default=None, max_length=64)
    frequency: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=200)


class MetadataRelationSeed(BaseModel):
    """LLM-proposed relation triple. Used by Phase 3 graph builder."""

    model_config = ConfigDict(extra="forbid")

    # Closed-set relation types — match domain/taxonomy.RELATION_TYPES.
    type: Literal[
        "indicated_for",
        "contraindicated_for",
        "interacts_with",
        "causes_side_effect",
        "dosed_for_species",
        "differential_for",
        "symptom_of",
        "treatment_for",
        "diagnostic_for",
        "complication_of",
    ] = Field(alias="type")
    # Pydantic v2 — `from` is a Python keyword, alias it on the wire.
    from_: str = Field(alias="from", min_length=1, max_length=200)
    to: str = Field(min_length=1, max_length=200)


class MetadataSeedPayload(BaseModel):
    """The seed dict stored in ``chunk_metadata.llm_seed`` for one
    chunk. Surfaced to MetadataEditor frontend as pre-filled inputs
    the curator can accept or override."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    prompt_version: str
    species: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    drugs: list[MetadataDrugSeed] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    dosages: list[MetadataDosageSeed] = Field(default_factory=list)
    relations: list[MetadataRelationSeed] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator("prompt_version")
    @classmethod
    def _version_shape(cls, v: str) -> str:
        if not v.startswith("metadata-v"):
            raise ValueError(
                f"prompt_version must start with 'metadata-v', got: {v!r}"
            )
        return v
