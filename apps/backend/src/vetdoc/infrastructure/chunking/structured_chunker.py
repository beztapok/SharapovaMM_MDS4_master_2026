"""Sprint 2 of specs/phase-1-structured-content.

Pure data transformation: given a validated structure dict (the one VLM
emitted and `parse_structured_content` validated), produce a list of
ChunkOut entries: one master + N children.

No DB, no I/O — this module is unit-testable in isolation. The chunk_document
use case calls it and persists the rows.

Per spec §FR-SC3, each kind generates a different set of children:
  decision_tree → one child per terminal outcome (path conditions inlined)
  procedure     → one child per step (action + optional duration/notes)
  matrix        → one child per non-null cell (row × col = value)
  conditional_dosing → 1 base + one child per modifier (condition+adjustment)
  differential  → one child per differential (presentation → diagnosis)
  correlation   → one child per effect (trigger → parameter direction)
"""

from __future__ import annotations

import hashlib
from uuid import UUID, uuid4

from vetdoc.infrastructure.chunking.langchain_chunker import ChunkOut


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# These kinds are a VLM description of a SINGLE diagram (a life-cycle figure,
# a distribution map). The master narrative already captures the whole image as
# one coherent description, so exploding it into per-stage / per-transition /
# per-area child chunks over-fragments one figure into ~12 tiny rows (curator
# feedback 2026-06: "it's just a text description of the picture"). For these,
# emit the master only. The genuinely tabular kinds (procedure, matrix,
# conditional_dosing, decision_tree, differential, correlation) keep their
# children — there the per-row split is meaningful for retrieval.
_MASTER_ONLY_KINDS = frozenset({"life_cycle", "geographic_distribution"})


def build_structured_chunks(
    *,
    structure: dict,
    narrative: str,
    page_start: int,
    page_end: int,
    bbox: dict | None,
    heading_path: list[str],
    start_index: int = 0,
) -> list[ChunkOut]:
    """Build master + children chunks for a validated structured element.

    `start_index` is the document-wide chunk index for the master; children
    get start_index+1, +2, ... The caller is responsible for advancing its
    own counter after the returned list is consumed.

    Assumes `structure` matches the discriminated-union shape produced by
    `domain.structured_content.parse_structured_content` (i.e. has `kind`
    and `data` keys). Behavior on invalid input is undefined — validate
    upstream.
    """
    kind: str = structure["kind"]
    data: dict = structure["data"]

    sc_id = uuid4()
    master_id = uuid4()

    master = ChunkOut(
        index=start_index,
        text=narrative,
        content_type=f"structured_{kind}_master",
        page_start=page_start,
        page_end=page_end,
        bbox=bbox,
        heading_path=list(heading_path),
        source_hash=_hash(narrative),
        id=master_id,
        structured_content_id=sc_id,
        structured_content_kind=kind,
        structured_content_role="master",
        structured_content_index=None,
        parent_chunk_id=None,
        structure=structure,
    )

    # Image-description kinds (life-cycle figure, distribution map) → master
    # only; the narrative already is the whole description.
    if kind in _MASTER_ONLY_KINDS:
        return [master]

    children_fn = _CHILDREN_BUILDERS[kind]
    children = children_fn(
        sc_id=sc_id,
        master_id=master_id,
        data=data,
        page_start=page_start,
        page_end=page_end,
        bbox=bbox,
        heading_path=heading_path,
    )
    # Assign sequential indices to children
    for offset, ch in enumerate(children, start=1):
        ch.index = start_index + offset

    return [master, *children]


# ───────────────────── decision_tree ─────────────────────


def _walk_to_outcome(data: dict, outcome_id: str) -> list[str]:
    """BFS from root_node_id to the outcome id, returning the list of
    "[question] = YES|NO" conditions along the winning path.

    Returns [] if the outcome is unreachable from the root (malformed tree).
    Has a depth cap of 50 to avoid infinite loops on tree-with-cycle input
    (the validator only checks shape, not acyclicity).
    """
    nodes = {n["id"]: n for n in data["nodes"]}
    root = data["root_node_id"]
    if root not in nodes:
        return []

    # BFS: each entry is (current_node_id, conditions_so_far)
    from collections import deque
    queue: deque[tuple[int, list[str]]] = deque([(root, [])])
    seen: set[tuple[int, int]] = set()  # (node_id, depth) to bound cycles
    depth = 0

    while queue and depth < 50:
        layer_size = len(queue)
        for _ in range(layer_size):
            node_id, conds = queue.popleft()
            if node_id not in nodes:
                continue
            node = nodes[node_id]
            for branch_value, label in ((node["yes"], "YES"), (node["no"], "NO")):
                new_conds = conds + [f'"{node["question"]}" = {label}']
                if isinstance(branch_value, str):
                    if branch_value == outcome_id:
                        return new_conds
                    # str that doesn't match → dead-end branch to another outcome
                    continue
                if isinstance(branch_value, int):
                    key = (branch_value, depth)
                    if key in seen:
                        continue
                    seen.add(key)
                    queue.append((branch_value, new_conds))
        depth += 1
    return []


def _children_decision_tree(
    *, sc_id: UUID, master_id: UUID, data: dict, **chunk_kwargs
) -> list[ChunkOut]:
    """One chunk per outcome — inlines the conditions on the path from root.
    Vector search can then hit "indoor cat + no contact" → Group A chunk
    directly without needing to walk the master."""
    out: list[ChunkOut] = []
    for idx, outcome in enumerate(data["outcomes"]):
        conds = _walk_to_outcome(data, outcome["id"])
        if conds:
            conditions_text = " AND ".join(conds)
            text = f"IF {conditions_text} → {outcome['label']}: {outcome['summary']}"
        else:
            # Unreachable outcome — still emit but without conditions; the
            # agent will at least know this outcome exists.
            text = f"{outcome['label']}: {outcome['summary']}"
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_decision_tree_outcome",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="decision_tree",
                structured_content_role="child",
                structured_content_index=idx,
                parent_chunk_id=master_id,
                structure=None,
            )
        )
    return out


# ───────────────────── procedure ─────────────────────


def _children_procedure(
    *, sc_id: UUID, master_id: UUID, data: dict, **chunk_kwargs
) -> list[ChunkOut]:
    """One chunk per step. Preconditions/termination_criteria stay on master."""
    out: list[ChunkOut] = []
    for step in data["steps"]:
        parts = [f"Step {step['index']}: {step['action']}"]
        if step.get("duration"):
            parts.append(f"Duration: {step['duration']}")
        if step.get("notes"):
            parts.append(f"Notes: {step['notes']}")
        text = ". ".join(parts) + f" (procedure: {data['topic']})"
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_procedure_step",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="procedure",
                structured_content_role="child",
                structured_content_index=step["index"],
                parent_chunk_id=master_id,
                structure=None,
            )
        )
    return out


# ───────────────────── matrix ─────────────────────


def _children_matrix(
    *, sc_id: UUID, master_id: UUID, data: dict, **chunk_kwargs
) -> list[ChunkOut]:
    """One chunk per cell. row × col → value gets a tight self-contained text."""
    out: list[ChunkOut] = []
    topic = data["topic"]
    row_axis = data["row_axis"]
    col_axis = data["col_axis"]
    for idx, cell in enumerate(data["cells"]):
        text = (
            f'{topic}: {row_axis}="{cell["row"]}" × '
            f'{col_axis}="{cell["col"]}" → {cell["value"]}'
        )
        if cell.get("note"):
            text += f". Note: {cell['note']}"
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_matrix_cell",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="matrix",
                structured_content_role="child",
                structured_content_index=idx,
                parent_chunk_id=master_id,
                structure=None,
            )
        )
    return out


# ───────────────────── conditional_dosing ─────────────────────


def _format_dose(dose: dict) -> str:
    parts = []
    if dose.get("amount"):
        unit = dose.get("unit", "")
        parts.append(f"{dose['amount']} {unit}".strip())
    if dose.get("route"):
        parts.append(dose["route"])
    if dose.get("frequency"):
        parts.append(dose["frequency"])
    return " ".join(parts)


def _children_dosing(
    *, sc_id: UUID, master_id: UUID, data: dict, **chunk_kwargs
) -> list[ChunkOut]:
    """1 base chunk + 1 per modifier. Base chunk states the default dose,
    modifier chunks tie a condition to its adjusted dose."""
    out: list[ChunkOut] = []
    drug = data["drug"]
    species_list = ", ".join(data["species"])
    base_text = (
        f"{drug} base dose for {species_list}: {_format_dose(data['base_dose'])}"
    )

    out.append(
        ChunkOut(
            text=base_text,
            content_type="structured_dosing_base",
            source_hash=_hash(base_text),
            heading_path=list(chunk_kwargs["heading_path"]),
            page_start=chunk_kwargs["page_start"],
            page_end=chunk_kwargs["page_end"],
            bbox=chunk_kwargs["bbox"],
            structured_content_id=sc_id,
            structured_content_kind="conditional_dosing",
            structured_content_role="child",
            structured_content_index=0,
            parent_chunk_id=master_id,
            structure=None,
        )
    )

    for idx, mod in enumerate(data.get("modifiers") or []):
        # Build a merged dose view: base values with modifier overrides.
        merged = {**data["base_dose"], **{k: v for k, v in mod["adjustment"].items() if v}}
        text = (
            f"{drug} for {species_list} when {mod['condition']}: "
            f"{_format_dose(merged)}"
        )
        if mod.get("rationale"):
            text += f". Rationale: {mod['rationale']}"
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_dosing_modifier",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="conditional_dosing",
                structured_content_role="child",
                structured_content_index=idx + 1,  # 0 is base
                parent_chunk_id=master_id,
                structure=None,
            )
        )
    return out


# ───────────────────── differential ─────────────────────


def _children_differential(
    *, sc_id: UUID, master_id: UUID, data: dict, **chunk_kwargs
) -> list[ChunkOut]:
    """One chunk per differential. Each carries the presentation context so
    vector search can land on the right diagnosis-presentation pair."""
    out: list[ChunkOut] = []
    presentation = data["presentation"]
    for idx, diff in enumerate(data["differentials"]):
        parts = [f"{presentation} → {diff['diagnosis']} ({diff['likelihood']} likelihood)"]
        if diff.get("indicators"):
            parts.append(f"Indicators: {', '.join(diff['indicators'])}")
        text = ". ".join(parts)
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_differential_item",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="differential",
                structured_content_role="child",
                structured_content_index=idx,
                parent_chunk_id=master_id,
                structure=None,
            )
        )
    return out


# ───────────────────── correlation ─────────────────────


def _children_correlation(
    *, sc_id: UUID, master_id: UUID, data: dict, **chunk_kwargs
) -> list[ChunkOut]:
    """One chunk per effect."""
    out: list[ChunkOut] = []
    trigger = data["trigger"]
    for idx, eff in enumerate(data["effects"]):
        direction = eff.get("direction")
        threshold = eff.get("threshold")
        parts = [f"{trigger} → {eff['parameter']}"]
        if direction:
            arrow = {"increase": "↑", "decrease": "↓", "no_change": "="}[direction]
            parts[0] += f" {arrow}"
        if threshold:
            parts.append(f"threshold: {threshold}")
        text = ". ".join(parts)
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_correlation_effect",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="correlation",
                structured_content_role="child",
                structured_content_index=idx,
                parent_chunk_id=master_id,
                structure=None,
            )
        )
    return out


# ───────────────────── life_cycle ─────────────────────


def _children_life_cycle(
    *, sc_id: UUID, master_id: UUID, data: dict, **chunk_kwargs
) -> list[ChunkOut]:
    """One chunk per stage + one per transition + one zoonotic-flag chunk.

    Stages and transitions are independent semantic units a curator might
    query separately ("where does Toxocara adult live?" vs "how does
    Toxocara transmit to puppies?"). The zoonotic flag gets its own chunk
    so a Phase 2 vector hit on "is Toxocara zoonotic?" lands directly on
    the answer without depending on transition wording.
    """
    out: list[ChunkOut] = []
    organism = data["organism"]
    idx_counter = 0

    # Stage chunks: one per biological stage.
    for stage in data["stages"]:
        parts = [
            f"{organism} stage '{stage['id']}' is located in {stage['location']}"
        ]
        if stage.get("duration"):
            parts.append(f"persists for {stage['duration']}")
        if stage.get("description"):
            parts.append(stage["description"])
        text = ". ".join(parts) + "."
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_life_cycle_stage",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="life_cycle",
                structured_content_role="child",
                structured_content_index=idx_counter,
                parent_chunk_id=master_id,
                structure=None,
            )
        )
        idx_counter += 1

    # Transition chunks: one per arrow.
    for trans in data["transitions"]:
        text = (
            f"{organism} transmits from '{trans['from_stage']}' to "
            f"'{trans['to_stage']}' via {trans['mechanism']}"
        )
        if trans.get("notes"):
            text += f". {trans['notes']}"
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_life_cycle_transition",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="life_cycle",
                structured_content_role="child",
                structured_content_index=idx_counter,
                parent_chunk_id=master_id,
                structure=None,
            )
        )
        idx_counter += 1

    # Dedicated zoonotic chunk — only when true. If the organism is NOT
    # zoonotic, no chunk is emitted (negative facts pollute vector search).
    if data.get("zoonotic"):
        hosts_str = ", ".join(data.get("hosts") or [])
        text = (
            f"{organism} is zoonotic — humans can be infected. "
            f"Hosts involved: {hosts_str}."
        )
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_life_cycle_zoonotic",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="life_cycle",
                structured_content_role="child",
                structured_content_index=idx_counter,
                parent_chunk_id=master_id,
                structure=None,
            )
        )

    return out


# ───────────────────── dispatch ─────────────────────


# ───────────────────── geographic_distribution ─────────────────────


def _children_geographic_distribution(
    *, sc_id: UUID, master_id: UUID, data: dict, **chunk_kwargs
) -> list[ChunkOut]:
    """One chunk per (variant, area) pair + one summary chunk per variant.

    Two retrieval targets:
      - per-area chunks answer "is X endemic in country Y?" directly
        (each chunk mentions one country and the prevalence verdict)
      - per-variant summary chunks answer "where is variant Z found?"
        (full country list for the strain)

    This duplication is intentional — vector search ranks differently for
    "is Echinococcus in Italy" (country-anchored) vs "where is sheep strain
    found" (variant-anchored). One canonical chunk wouldn't serve both well.
    """
    out: list[ChunkOut] = []
    organism = data["organism"]
    scope = data["scope"]
    idx_counter = 0

    for variant in data["variants"]:
        name = variant["name"]
        prevalence = variant["prevalence"]
        areas = variant["areas"]

        # Per-area chunks — one per country/region listed
        for area in areas:
            if name == "primary":
                text = (
                    f"In {area}, {organism} has {prevalence} prevalence "
                    f"(scope: {scope})."
                )
            else:
                text = (
                    f"In {area}, {organism} {name} has {prevalence} "
                    f"prevalence (scope: {scope})."
                )
            out.append(
                ChunkOut(
                    text=text,
                    content_type="structured_geographic_distribution_area",
                    source_hash=_hash(text),
                    heading_path=list(chunk_kwargs["heading_path"]),
                    page_start=chunk_kwargs["page_start"],
                    page_end=chunk_kwargs["page_end"],
                    bbox=chunk_kwargs["bbox"],
                    structured_content_id=sc_id,
                    structured_content_kind="geographic_distribution",
                    structured_content_role="child",
                    structured_content_index=idx_counter,
                    parent_chunk_id=master_id,
                    structure=None,
                )
            )
            idx_counter += 1

        # Per-variant summary chunk — full country list for the strain
        areas_str = ", ".join(areas)
        if name == "primary":
            text = (
                f"{organism} has {prevalence} prevalence in: {areas_str} "
                f"(map scope: {scope})."
            )
        else:
            text = (
                f"{organism} {name} has {prevalence} prevalence in: "
                f"{areas_str} (map scope: {scope})."
            )
        out.append(
            ChunkOut(
                text=text,
                content_type="structured_geographic_distribution_variant",
                source_hash=_hash(text),
                heading_path=list(chunk_kwargs["heading_path"]),
                page_start=chunk_kwargs["page_start"],
                page_end=chunk_kwargs["page_end"],
                bbox=chunk_kwargs["bbox"],
                structured_content_id=sc_id,
                structured_content_kind="geographic_distribution",
                structured_content_role="child",
                structured_content_index=idx_counter,
                parent_chunk_id=master_id,
                structure=None,
            )
        )
        idx_counter += 1

    return out


_CHILDREN_BUILDERS = {
    "decision_tree": _children_decision_tree,
    "procedure": _children_procedure,
    "matrix": _children_matrix,
    "conditional_dosing": _children_dosing,
    "differential": _children_differential,
    "correlation": _children_correlation,
    "life_cycle": _children_life_cycle,
    "geographic_distribution": _children_geographic_distribution,
}


def regenerate_children(
    *,
    structure: dict,
    master_chunk_id: UUID,
    structured_content_id: UUID,
    page_start: int,
    page_end: int,
    bbox: dict | None,
    heading_path: list[str],
    start_index: int,
) -> list[ChunkOut]:
    """Rebuild just the children for a structured element whose master
    already exists. Used by the curator-edit endpoint
    (PATCH /chunks/{id}/structure): the master row stays, only the children
    are regenerated from the new structure.

    `start_index` is the chunks.index for the FIRST child; subsequent
    children get start_index+1, +2, ...
    """
    kind: str = structure["kind"]
    data: dict = structure["data"]
    children_fn = _CHILDREN_BUILDERS[kind]
    children = children_fn(
        sc_id=structured_content_id,
        master_id=master_chunk_id,
        data=data,
        page_start=page_start,
        page_end=page_end,
        bbox=bbox,
        heading_path=heading_path,
    )
    for offset, ch in enumerate(children, start=0):
        ch.index = start_index + offset
    return children


__all__ = [
    "ChunkOut",
    "build_structured_chunks",
    "regenerate_children",
]
