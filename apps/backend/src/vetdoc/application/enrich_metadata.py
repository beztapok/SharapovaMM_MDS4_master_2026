"""Use case: edit chunk metadata.

OWASP A03 + Plan invariant №2 (graph-readiness):
Every species value runs through taxonomy.normalize_species; raw labels
('кіт', 'feline', 'cat') all collapse to canonical 'cat'. Drug categories
and relation types are validated against closed enums in taxonomy.py.

Returning 422 with a precise diagnostic ("'unknown_species' is not a
recognized species — see /api/taxonomy/species") is the right behaviour:
storing unnormalized values would fragment the Phase 3 knowledge graph.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from vetdoc.domain.taxonomy import (
    DRUG_CATEGORIES,
    RELATION_TYPES,
    VALID_SPECIES,
    normalize_species,
)
from vetdoc.schemas.chunk import ChunkMetadataPatch


class EnrichmentError(ValueError):
    """Raised when metadata violates the graph-readiness contract.

    API layer translates to 422 Unprocessable Entity.
    """


@dataclass
class NormalizedMetadata:
    species: list[str] | None
    topics: list[str] | None
    drugs: list[dict] | None
    conditions: list[dict] | None
    dosages: list[dict] | None
    relations: list[dict] | None
    confidence: float | None


def normalize_patch(payload: ChunkMetadataPatch) -> NormalizedMetadata:
    """Validate + normalize an incoming metadata patch. Pure function."""

    species_norm: list[str] | None = None
    if payload.species is not None:
        seen: set[str] = set()
        normalized: list[str] = []
        for raw in payload.species:
            canonical = normalize_species(raw)
            if canonical is None:
                raise EnrichmentError(
                    f"'{raw}' is not a recognized species. "
                    f"Allowed: {', '.join(VALID_SPECIES)}"
                )
            if canonical not in seen:
                seen.add(canonical)
                normalized.append(canonical)
        species_norm = normalized

    drugs_norm: list[dict] | None = None
    if payload.drugs is not None:
        drugs_norm = []
        for d in payload.drugs:
            if d.category not in DRUG_CATEGORIES:
                raise EnrichmentError(
                    f"drug.category '{d.category}' invalid. "
                    f"Allowed: {', '.join(DRUG_CATEGORIES)}"
                )
            drugs_norm.append(d.model_dump())

    relations_norm: list[dict] | None = None
    if payload.relations is not None:
        relations_norm = []
        for r in payload.relations:
            if r.relation not in RELATION_TYPES:
                raise EnrichmentError(
                    f"relation.relation '{r.relation}' invalid. "
                    f"Allowed: {', '.join(RELATION_TYPES)}"
                )
            relations_norm.append(r.model_dump())

    dosages_norm: list[dict] | None = None
    if payload.dosages is not None:
        dosages_norm = []
        for d in payload.dosages:
            if d.dose_max < d.dose_min:
                raise EnrichmentError(
                    f"dosage.dose_max ({d.dose_max}) cannot be less than "
                    f"dose_min ({d.dose_min})"
                )
            canonical_species = normalize_species(d.species)
            if canonical_species is None:
                raise EnrichmentError(
                    f"dosage.species '{d.species}' is not a recognized species"
                )
            payload_dump = d.model_dump()
            payload_dump["species"] = canonical_species
            dosages_norm.append(payload_dump)

    conditions_norm: list[dict] | None = None
    if payload.conditions is not None:
        conditions_norm = [c.model_dump() for c in payload.conditions]

    return NormalizedMetadata(
        species=species_norm,
        topics=payload.topics,
        drugs=drugs_norm,
        conditions=conditions_norm,
        dosages=dosages_norm,
        relations=relations_norm,
        confidence=payload.confidence,
    )


def apply_patch(existing: dict, normalized: NormalizedMetadata) -> dict:
    """Merge normalized fields into the existing JSONB shape (skip None values)."""
    out = dict(existing)
    if normalized.species is not None:
        out["species"] = normalized.species
    if normalized.topics is not None:
        out["topics"] = normalized.topics
    if normalized.drugs is not None:
        out["drugs"] = normalized.drugs
    if normalized.conditions is not None:
        out["conditions"] = normalized.conditions
    if normalized.dosages is not None:
        out["dosages"] = normalized.dosages
    if normalized.relations is not None:
        out["relations"] = normalized.relations
    if normalized.confidence is not None:
        out["confidence"] = normalized.confidence
    return out


# Identifier intentionally unused at this layer — kept for symmetry with
# repositories that may need it.
def _accept(_: UUID) -> None: ...
