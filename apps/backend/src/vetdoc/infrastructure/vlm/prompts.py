"""Kind-aware prompts for the VLM.

Two families of prompts:

1. **Narrative prompts** (`_PROMPTS` / `get_prompt_for_kind`) — produce a
   plain-text description suitable for direct chunk insertion. Used for
   simple visual elements (clinical photos, microscopy, charts) where there
   is nothing to walk programmatically.

2. **Structured prompts** (`_STRUCTURED_PROMPTS` /
   `get_structured_prompt_for_kind`) — produce a JSON object with both a
   `narrative` (for the master chunk's embedding) and a `structure`
   (kind-specific schema parsed by `domain.structured_content`). Used for
   the 6 structured kinds: decision_tree, procedure, matrix,
   conditional_dosing, differential, correlation. See
   `specs/phase-1-structured-content/spec.md`.

The system prompt fixes the role and the "never invent" guardrail — critical
for medical content (plan §0.4: hallucinated dosages = legal liability).
"""

SYSTEM_PROMPT = (
    "You are a veterinary medical expert producing entries for a clinical "
    "knowledge base. Be precise, complete, and never invent information not "
    "visible in the image. Preserve all medical terminology exactly as shown. "
    "Reply in the language of any text in the image, defaulting to the language "
    "of the textbook caption (Ukrainian for UA books, English for EN books)."
)


_PROMPTS: dict[str, str] = {
    "clinical_photo": (
        "This is a clinical veterinary photograph. Describe in 3-5 sentences: "
        "(1) animal/species, (2) body part, (3) visible findings (lesions, color, "
        "texture, distribution), (4) clinical interpretation if reasonably inferable. "
        "Do NOT diagnose conditions not directly observable."
    ),
    "microbiology": (
        "This is a microbiological culture image (Petri dish / agar). Describe in "
        "3-5 sentences: morphology of colonies, color, texture, growth pattern, "
        "and the likely organism if recognizable. Always note that morphology "
        "alone is insufficient — final identification requires laboratory tests."
    ),
    "microscopy": (
        "This is a microscopy image from a veterinary textbook. Describe in 3-5 "
        "sentences: visible structures (cells, conidia, hyphae, spores), shape, "
        "stain/color, and the organism if identifiable by morphology."
    ),
    "chart": (
        "This is a chart/graph from a veterinary textbook. Describe: "
        "(1) what the X-axis represents with units, "
        "(2) what the Y-axis represents with units, "
        "(3) each visible curve/series and what it represents, "
        "(4) key threshold values, reference ranges, or critical cutoffs, "
        "(5) clinical interpretation. Be precise with numerical values."
    ),
    "flowchart": (
        "This is a clinical decision flowchart. Convert it to a numbered "
        "step-by-step protocol that a veterinary operator can follow. "
        "For decision points use IF/THEN/ELSE format: "
        "'IF [condition] THEN [action]. ELSE [alternative action].' "
        "Preserve ALL box text exactly, including abbreviations (CDV, CAV, CPV, "
        "MDA, etc). Note final outcomes for each branch."
    ),
    "table_image": (
        "This is a table from a veterinary textbook that the document parser "
        "could not extract as structured data. Reproduce it as a GitHub-Flavored "
        "Markdown table with | and --- separators. Preserve ALL cell content "
        "exactly, including abbreviations, units, and numerical values. Include "
        "column headers.\n"
        "\n"
        "FOOTNOTE HANDLING (important):\n"
        "If the table region contains footnote markers (`*`, `**`, `***`, `†`, "
        "`‡`, `§`, or glossary abbreviations like `p.i.`) and the footnote "
        "definitions are visible below or beside the table, INLINE each "
        "definition directly INTO the cell(s) where its marker appears, using "
        "the form `cell-text (definition)`. Do NOT output the footnote "
        "definitions as a separate block below the Markdown table — they must "
        "end up inside the cells they annotate. If a definition is not visible "
        "in the cropped region, keep the marker in the cell verbatim.\n"
        "\n"
        "Example. If the cropped image shows a table with a header cell `Вид*` "
        "and below the table the line `* Lipid-independent yeasts grow on "
        "standard mycology media`, your output cell becomes "
        "`Вид (Lipid-independent yeasts grow on standard mycology media)` — and "
        "no separate footnote line appears under the table."
    ),
    "histology": (
        "This is a histology slide from a veterinary textbook. Describe in 3-5 "
        "sentences: tissue type, magnification context, visible cellular features, "
        "stain (H&E, PAS, etc) if identifiable, and pathological findings."
    ),
    "default": (
        "This is a figure from a veterinary textbook. Describe its content for a "
        "veterinary clinical knowledge base in 3-5 sentences. Include ALL visible "
        "text, labels, and annotations. If it's a protocol or algorithm use "
        "numbered steps. If it's a data visualization describe axes, values, "
        "and trends. Preserve all medical terminology exactly."
    ),
}


# Docling PictureClassificationLabel → our kind. Falls back to "default".
_DOCLING_LABEL_MAP = {
    "flow_chart": "flowchart",
    "bar_chart": "chart",
    "line_chart": "chart",
    "scatter_chart": "chart",
    "pie_chart": "chart",
    "box_plot": "chart",
    "heatmap": "chart",
    "stacked_bar_chart": "chart",
    "natural_image": "clinical_photo",
    "photograph": "clinical_photo",
    "table": "table_image",
}


def get_prompt_for_kind(kind: str | None) -> str:
    """Return the prompt text for a kind.

    Accepts either an internal kind ("flowchart", "clinical_photo", ...) or
    a raw Docling PictureClassificationLabel ("flow_chart", "bar_chart", ...).
    Unknown kinds fall back to the default prompt — never crashes.
    """
    if not kind:
        return _PROMPTS["default"]
    # Try direct match first (internal kinds), then Docling-label mapping.
    resolved = _PROMPTS.get(kind) or _PROMPTS.get(_DOCLING_LABEL_MAP.get(kind, ""), None)
    return resolved or _PROMPTS["default"]


# ─────────────────── Structured-content prompts ───────────────────
#
# Each prompt asks the VLM to emit a single JSON object with shape:
#   { "narrative": "<plain-text protocol>", "structure": <kind-specific> }
# When the image clearly does NOT match the requested kind, the VLM is told
# to set "structure" to null and the soft-fallback path in the client will
# treat it as a narrative-only chunk (no children).
#
# Schemas are embedded inline so the model can copy field names exactly.
# Few-shot examples are deliberately small — one realistic vet case per
# kind — to anchor format without bloating the prompt.

_STRUCTURED_PROMPTS: dict[str, str] = {
    "decision_tree": (
        "OUTPUT FORMAT: raw JSON only. No prose. No Markdown fences. No "
        "preamble like 'Here is...'. Start with `{` and end with `}`. "
        "Any non-JSON text in the response will be discarded.\n\n"
        "This image is a clinical decision flowchart. Return a SINGLE JSON "
        "object with two fields:\n"
        "\n"
        "  {\n"
        '    "narrative": "<numbered protocol text, suitable for a curator '
        'to read>",\n'
        '    "structure": {\n'
        '      "kind": "decision_tree",\n'
        '      "data": {\n'
        '        "topic": "<one-line topic>",\n'
        '        "root_node_id": 1,\n'
        '        "nodes": [\n'
        '          { "id": 1, "question": "<condition>", '
        '"yes": <next_node_id_or_outcome_id>, '
        '"no": <next_node_id_or_outcome_id> }\n'
        '        ],\n'
        '        "outcomes": [\n'
        '          { "id": "A", "label": "<short_label>", '
        '"summary": "<recommendation text>" }\n'
        '        ]\n'
        '      }\n'
        '    }\n'
        "  }\n"
        "\n"
        "Rules:\n"
        " - Use SMALL integer node ids starting at 1.\n"
        " - Use SHORT uppercase outcome ids (A, B, C, D, ...).\n"
        " - In `yes`/`no`, point at either another node id (int) or an "
        "outcome id (str).\n"
        " - Preserve all box text exactly; do not paraphrase medical terms.\n"
        " - If the image is NOT a decision tree, set `structure` to null and "
        "fill only `narrative`."
    ),

    "procedure": (
        "OUTPUT FORMAT: raw JSON only. No prose. No Markdown fences. No preamble like 'Here is...'. Start with `{` and end with `}`. Any non-JSON text in the response will be discarded.\n\n"
        "This image describes a stepwise clinical procedure (CPR, anesthesia "
        "induction, surgical prep, etc). Return a SINGLE JSON object:\n"
        "\n"
        "  {\n"
        '    "narrative": "<numbered step-by-step description>",\n'
        '    "structure": {\n'
        '      "kind": "procedure",\n'
        '      "data": {\n'
        '        "topic": "<one-line topic>",\n'
        '        "preconditions": ["<condition_1>", "..."],\n'
        '        "steps": [\n'
        '          { "index": 1, "action": "<verb-led action>", '
        '"duration": "<optional, e.g. 10s>", "notes": "<optional>" }\n'
        '        ],\n'
        '        "termination_criteria": ["<criterion_1>", "..."]\n'
        '      }\n'
        '    }\n'
        "  }\n"
        "\n"
        "Rules:\n"
        " - `steps` MUST be ordered; `index` starts at 1 and increments by 1.\n"
        " - Preconditions list pre-existing assumptions, NOT first steps.\n"
        " - Termination criteria list when to STOP (ROSC, max duration, etc).\n"
        " - If not a stepwise procedure, set `structure` to null."
    ),

    "matrix": (
        "OUTPUT FORMAT: raw JSON only. No prose. No Markdown fences. No preamble like 'Here is...'. Start with `{` and end with `}`. Any non-JSON text in the response will be discarded.\n\n"
        "This image is a cross-reference table (drug-drug interactions, "
        "drug-species safety, symptom-cause matrix, etc). Return a SINGLE "
        "JSON object:\n"
        "\n"
        "  {\n"
        '    "narrative": "<readable summary of the matrix and what each '
        'cell means>",\n'
        '    "structure": {\n'
        '      "kind": "matrix",\n'
        '      "data": {\n'
        '        "topic": "<one-line topic>",\n'
        '        "row_axis": "<what each row represents>",\n'
        '        "col_axis": "<what each column represents>",\n'
        '        "cells": [\n'
        '          { "row": "<row_label>", "col": "<col_label>", '
        '"value": "<cell_value>", "note": "<optional>" }\n'
        '        ]\n'
        '      }\n'
        '    }\n'
        "  }\n"
        "\n"
        "Rules:\n"
        " - Include EVERY non-empty cell; do not skip values.\n"
        " - Preserve row/col labels exactly (drug names, species, etc).\n"
        " - If not a matrix, set `structure` to null."
    ),

    "conditional_dosing": (
        "OUTPUT FORMAT: raw JSON only. No prose. No Markdown fences. No preamble like 'Here is...'. Start with `{` and end with `}`. Any non-JSON text in the response will be discarded.\n\n"
        "This image is a dosing table or recommendation with conditional "
        "modifiers (e.g. 'reduce by 50% in renal insufficiency'). Return a "
        "SINGLE JSON object:\n"
        "\n"
        "  {\n"
        '    "narrative": "<readable text describing base dose + modifiers>",\n'
        '    "structure": {\n'
        '      "kind": "conditional_dosing",\n'
        '      "data": {\n'
        '        "drug": "<canonical drug name in English>",\n'
        '        "species": ["cat", "dog", "..."],\n'
        '        "base_dose": { "amount": "<e.g. 10-20>", "unit": "<mg/kg>", '
        '"route": "<PO/IV/SC>", "frequency": "<q12h>" },\n'
        '        "modifiers": [\n'
        '          { "condition": "<e.g. renal_insufficiency>",\n'
        '            "adjustment": { "amount": "...", "frequency": "..." },\n'
        '            "rationale": "<optional>" }\n'
        '        ]\n'
        '      }\n'
        '    }\n'
        "  }\n"
        "\n"
        "Rules:\n"
        " - `amount` is a STRING — corpus uses ranges like '10-20'.\n"
        " - `adjustment` is partial: only include fields the modifier "
        "actually overrides.\n"
        " - `species` must be from the canonical list (cat, dog, rabbit, "
        "etc); avoid life stages.\n"
        " - If not a dosing table, set `structure` to null."
    ),

    "differential": (
        "OUTPUT FORMAT: raw JSON only. No prose. No Markdown fences. No preamble like 'Here is...'. Start with `{` and end with `}`. Any non-JSON text in the response will be discarded.\n\n"
        "This image lists differential diagnoses for a clinical presentation. "
        "Return a SINGLE JSON object:\n"
        "\n"
        "  {\n"
        '    "narrative": "<readable summary listing differentials>",\n'
        '    "structure": {\n'
        '      "kind": "differential",\n'
        '      "data": {\n'
        '        "presentation": "<e.g. icterus in cat>",\n'
        '        "differentials": [\n'
        '          { "diagnosis": "<name>", '
        '"likelihood": "high|medium|low|low-medium|rare", '
        '"indicators": ["<sign_1>", "..."] }\n'
        '        ],\n'
        '        "diagnostic_priority": ["<test_1>", "..."]\n'
        '      }\n'
        '    }\n'
        "  }\n"
        "\n"
        "Rules:\n"
        " - `likelihood` MUST be one of the exact 5 values listed above.\n"
        " - `indicators` are observable signs supporting that diagnosis.\n"
        " - `diagnostic_priority` lists tests in the order to perform them.\n"
        " - If not a differential list, set `structure` to null."
    ),

    "correlation": (
        "OUTPUT FORMAT: raw JSON only. No prose. No Markdown fences. No preamble like 'Here is...'. Start with `{` and end with `}`. Any non-JSON text in the response will be discarded.\n\n"
        "This image shows a physiological / anatomical correlation (e.g. "
        "Addison's disease → Na decreases, K increases). Return a SINGLE "
        "JSON object:\n"
        "\n"
        "  {\n"
        '    "narrative": "<readable description of the correlation>",\n'
        '    "structure": {\n'
        '      "kind": "correlation",\n'
        '      "data": {\n'
        '        "topic": "<one-line topic>",\n'
        '        "trigger": "<the cause, e.g. Addison\'s disease>",\n'
        '        "effects": [\n'
        '          { "parameter": "<e.g. Na>", '
        '"direction": "increase|decrease|no_change", '
        '"threshold": "<optional, e.g. <27>" }\n'
        '        ]\n'
        '      }\n'
        '    }\n'
        "  }\n"
        "\n"
        "Rules:\n"
        " - `direction` MUST be one of the exact 3 values (or null if only "
        "a threshold matters).\n"
        " - `threshold` is a string like '<27' or '>1.5x normal'.\n"
        " - List EVERY effect shown, even subtle ones.\n"
        " - If not a correlation diagram, set `structure` to null."
    ),
}


_STRUCTURED_PROMPTS["life_cycle"] = (
    "OUTPUT FORMAT: raw JSON only. No prose. No Markdown fences. No "
    "preamble like 'Here is...'. Start with `{` and end with `}`. "
    "Any non-JSON text in the response will be discarded.\n\n"
    "This image is a parasite / pathogen / pathogen-vector LIFE CYCLE "
    "diagram (e.g. Toxocara canis, Echinococcus, Dirofilaria — "
    "circulating eggs → hosts → adult → eggs). Return a SINGLE JSON "
    "object:\n"
    "\n"
    "  {\n"
    '    "narrative": "<plain-text description of the cycle stages and '
    'transmission routes>",\n'
    '    "structure": {\n'
    '      "kind": "life_cycle",\n'
    '      "data": {\n'
    '        "organism": "<scientific name, e.g. Toxocara canis>",\n'
    '        "primary_host": "<definitive host, e.g. dog>",\n'
    '        "hosts": ["dog", "small_mammals", "human", "..."],\n'
    '        "zoonotic": true | false,\n'
    '        "stages": [\n'
    '          { "id": "<short_id, e.g. egg>", '
    '"location": "<environment | host_tissue | ...>", '
    '"duration": "<optional, e.g. years>", '
    '"description": "<optional one-line>" }\n'
    '        ],\n'
    '        "transitions": [\n'
    '          { "from_stage": "<stage_id_or_host>", '
    '"to_stage": "<stage_id_or_host>", '
    '"mechanism": "<ingestion | transplacental | predation | …>", '
    '"notes": "<optional>" }\n'
    '        ]\n'
    '      }\n'
    '    }\n'
    "  }\n"
    "\n"
    "Rules:\n"
    " - `stages` are biological stages of the organism (egg, larva, "
    "infective_egg, adult). NOT hosts.\n"
    " - `hosts` are species involved (use canonical names: dog, cat, "
    "human, small_mammals, etc).\n"
    " - `zoonotic = true` ONLY if humans appear anywhere in the cycle.\n"
    " - Each transition has a clear MECHANISM (ingestion, transplacental, "
    "milk, predation, fecal-oral, contact). If unclear from the image, use "
    "the closest match.\n"
    " - If the image is NOT a life cycle diagram (e.g. a single "
    "anatomical sketch, a clinical photo), set `structure` to null."
)


_STRUCTURED_PROMPTS["geographic_distribution"] = (
    "OUTPUT FORMAT: raw JSON only. No prose. No Markdown fences. No "
    "preamble like 'Here is...'. Start with `{` and end with `}`. "
    "Any non-JSON text in the response will be discarded.\n\n"
    "This image is a MAP showing the geographic distribution of an "
    "organism / pathogen / drug restriction (e.g. Echinococcus granulosus "
    "in Europe, heartworm in the US, leishmaniasis in the Mediterranean). "
    "Return a SINGLE JSON object:\n"
    "\n"
    "  {\n"
    '    "narrative": "<plain-text summary of which regions are affected '
    'and by which variants>",\n'
    '    "structure": {\n'
    '      "kind": "geographic_distribution",\n'
    '      "data": {\n'
    '        "organism": "<scientific name, e.g. Echinococcus granulosus>",\n'
    '        "scope": "<region the map covers, e.g. Europe / Worldwide>",\n'
    '        "variants": [\n'
    '          { "name": "<strain or variant, e.g. sheep strain. '
    'Use \\"primary\\" when no variant distinction>",\n'
    '            "prevalence": "high | medium | low | endemic | sporadic | absent",\n'
    '            "areas": ["country or region name", "..."] }\n'
    '        ],\n'
    '        "legend_notes": "<optional explanation of legend symbols>"\n'
    '      }\n'
    '    }\n'
    "  }\n"
    "\n"
    "Rules:\n"
    " - List EVERY country / region shown in the legend or shaded on the "
    "map. Use the same name the map uses (e.g. 'Italy', 'France (south)').\n"
    " - `prevalence` MUST be one of the 6 exact values listed.\n"
    " - When the map shows multiple strains (sheep strain / pig strain / "
    "G6 etc), put each strain in its own `variants` entry.\n"
    " - When the map shows only presence/absence with no strain "
    "distinction, use `name: \"primary\"`.\n"
    " - If the image is NOT a geographic-distribution map, set "
    "`structure` to null."
)


# ─────────────────── Classification (Step 1 of auto-detect) ───────────────────
#
# When the curator picks "Auto-detect" instead of a specific kind, the worker
# first runs a cheap classification pass that tells us which extraction prompt
# to use next. Two-step flow: classify (this prompt) → extract (kind-specific
# prompt). See specs/phase-1-structured-content for the full pipeline.

CLASSIFICATION_PROMPT = (
    "OUTPUT FORMAT: raw JSON only. No prose. No Markdown fences. No "
    "preamble. Start with `{` and end with `}`.\n\n"
    "Look at this image from a veterinary textbook. Decide what KIND of "
    "content it contains and return ONLY this JSON:\n"
    "\n"
    '  { "kind": "<one_value_from_list_below>", '
    '"confidence": "high|medium|low", '
    '"reason": "<short justification, max 15 words>" }\n'
    "\n"
    "Allowed `kind` values and what each means:\n"
    " - paragraph         : plain body text, no special structure\n"
    " - table             : tabular data, rows × columns\n"
    " - section_header    : a heading or section title\n"
    " - document_index    : table of contents / list of figures\n"
    " - flowchart         : decision tree with IF/THEN branches → outcomes "
    "(e.g. Group A/B/C deworming protocol)\n"
    " - chart             : data visualisation with axes (bar/line/scatter)\n"
    " - picture           : clinical photograph / microscopy / opaque image "
    "with no parseable structure\n"
    " - procedure         : ordered stepwise protocol (CPR, anesthesia)\n"
    " - matrix            : cross-reference grid (drug × drug interactions, "
    "drug × species safety)\n"
    " - conditional_dosing: dose recommendation with modifiers (base dose "
    "plus 'if renal insufficiency reduce by 50%')\n"
    " - differential      : list of possible diagnoses for a presentation\n"
    " - correlation       : trigger → multiple effects (e.g. Addison's "
    "disease → ↓Na ↑K)\n"
    " - life_cycle        : parasite / pathogen life cycle diagram with "
    "stages and transmission arrows\n"
    " - geographic_distribution: map showing endemic areas by region / "
    "country\n"
    " - unknown           : really doesn't fit any of the above\n"
    "\n"
    "Rules:\n"
    " - Pick exactly ONE kind. No mixes.\n"
    " - confidence='high' = clear and obvious; 'medium' = mostly matches; "
    "'low' = ambiguous, hard to tell.\n"
    " - When in doubt between flowchart and life_cycle: a decision tree "
    "asks IF/THEN questions about a single patient; a life cycle traces an "
    "organism through hosts over time.\n"
    " - When in doubt between matrix and table: a matrix carries a meaning "
    "in each cell (e.g. 'contraindicated' / 'safe'); a table is plain data.\n"
    " - When in doubt between picture and a specific structured kind: prefer "
    "the structured kind ONLY if you can confidently identify the structure."
)


def get_structured_prompt_for_kind(kind: str) -> str:
    """Return the structured-output prompt for one of the 6 kinds. Raises
    KeyError on unknown kind — caller is expected to pass a valid kind from
    `domain.structured_content.StructuredContentKind`."""
    return _STRUCTURED_PROMPTS[kind]


__all__ = [
    "SYSTEM_PROMPT",
    "CLASSIFICATION_PROMPT",
    "get_prompt_for_kind",
    "get_structured_prompt_for_kind",
]
