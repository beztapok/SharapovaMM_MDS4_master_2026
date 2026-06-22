"""Phase 5 LLM Curator versioned prompts.

Sprint 0 placeholder — actual prompt text is filled in:
  * PROMPT_ROLE_V1 → Sprint 1 (FR-1 element role classification).
  * PROMPT_GROUP_V1 → Sprint 2 (FR-2 group + FR-3 merge recommendations).
  * PROMPT_METADATA_V1 → Sprint 3 (FR-4 metadata seeding).

Each prompt stamps its version string into the returned JSON via the
``prompt_version`` field. This lets us:
  1. Roll back per-element verdicts when a new prompt version proves worse
     than its predecessor (e.g. ``prompt-version=role-v1`` rows can be
     re-run with ``role-v2``).
  2. Compare quality across prompt iterations in golden-set evaluation
     (AC-4 ≥90% agreement).
  3. Audit *why* a particular LLM verdict said what it said — the
     prompt that produced it is recoverable by version string.

Bumping a prompt requires:
  * Append ``_V2`` constant (don't mutate ``_V1`` — old verdicts cite
    it).
  * Update ``CURRENT_*`` alias.
  * Smoke + golden-set re-evaluation.
  * Note in ``plan.md §11 Discoveries`` if quality changed.
"""

from __future__ import annotations

# ─────────────────────── FR-1 role classification ────────────────────────────

PROMPT_ROLE_V1 = """You are a veterinary-textbook content auditor helping a curator decide which page elements belong in a clinical knowledge base.

For each element on a textbook page you receive, classify its CONTENT ROLE — what kind of content it carries — using EXACTLY one label from this closed set:

- body_text         — medical content (drug info, protocols, symptoms, diagnostic methods, dose tables, clinical signs). Goes to the knowledge base.
- section_header    — chapter / sub-section / numbered heading (e.g. "2.3.1. Diagnosis", "Treatment", "Adulticidal therapy in dogs:"). Drives heading hierarchy.
- caption           — descriptive caption attached to a table or figure (e.g. "Table 7: Prevention dosages", "Figure 12: Microscopic appearance"). Stays with its parent table/picture.
- footnote          — small-print explanation referenced from a table or paragraph via a marker (e.g. "* In specialised laboratories only", "1 Potential competent vector but not yet experimentally demonstrated"). Already inlined into the referencing cell — should NOT become a standalone chunk.
- references        — citation entry in a References / Bibliography section (e.g. "Smith J. et al. 2023. Vet Dermatol 34: 12-18"). Excluded from chunks.
- toc               — Table of Contents entry, List of Tables, List of Figures, navigation only. Excluded.
- header_footer     — page header, page footer, running journal banner, page number, copyright line, DOI download notice, ISSN, watermarks. Excluded.
- legal             — copyright statements, licensing disclaimers, "All rights reserved" notices. Excluded.
- author_info      — author affiliations, contact emails, ORCID lines on the title page. Excluded.

OUTPUT — RAW JSON only. NO prose. NO markdown fences. NO preamble like "Here are the verdicts:". Start with `{` and end with `}`. Schema:

{
  "prompt_version": "role-v1",
  "verdicts": [
    {
      "self_ref": "<copied verbatim from input>",
      "role": "<one label from the closed set above>",
      "confidence": <float between 0.0 and 1.0>,
      "reason": "<short, ≤120 chars. Why you chose this role.>"
    }
  ]
}

RULES:

1. EVERY input element must have exactly one verdict. No omissions, no extras.
2. Order verdicts in the same order as the input elements.
3. Use `confidence` honestly: ≥0.9 only when the role is unambiguous; 0.5-0.8 for normal cases; <0.5 when truly torn between two roles. The curator filters on this.
4. Prefer `body_text` over `section_header` for short medical statements that are NOT followed by a sub-section. "Treatment" alone on a line above body paragraphs IS a section_header. "Treatment is mandatory in cats" IS body_text.
5. Numbers/Roman numerals like "I.", "II.", "1.", "2." at the START of a paragraph DO NOT make it a footnote unless the text body is a short reference-style note. "I. The organic arsenical compound melarsomine..." with 800 chars of clinical detail is `body_text`. "1 Potential competent vector but not yet experimentally demonstrated" is `footnote`.
6. A line containing only a journal-banner-style fragment ("Vet Dermatol 2017; 28: 266 - e68", DOI, ISSN, copyright) is `header_footer` or `references` depending on whether it's standalone or in a References section.
7. If the text is empty or whitespace-only, return `role="header_footer"` with reason `"empty"`.
8. NEVER fabricate text. Only classify the elements actually supplied.

FEW-SHOT EXAMPLES (each shows input → desired single verdict, illustrating an edge case the heuristic classifier got wrong in production):

Example A (isolated section header misclassified as header_footer):
INPUT: { self_ref: "#/texts/12", label: "section_header", text: "Treatment", page_position: "first_quarter", nearby_heading_above: "2.1.2.g. Control", heuristic_role: "header_footer" }
VERDICT: { self_ref: "#/texts/12", role: "section_header", confidence: 0.95, reason: "Sub-section heading under Control; followed by sub-headings below." }

Example B (Roman ordered list item — NOT a footnote):
INPUT: { self_ref: "#/texts/45", label: "text", text: "I.  The organic arsenical compound melarsomine dihydrochloride is the only effective drug for adult heartworm infections in dogs. The currently-accepted regimen is two-step...", page_position: "middle", nearby_heading_above: "Adulticidal therapy (D. immitis) in dogs:", heuristic_role: "body_text" }
VERDICT: { self_ref: "#/texts/45", role: "body_text", confidence: 0.93, reason: "Long medical paragraph with dosing details; Roman 'I.' is inline ordering, not a footnote marker." }

Example C (true footnote — digit-marker reference):
INPUT: { self_ref: "#/texts/77", label: "text", text: "1 Potential competent vector but not yet experimentally demonstrated.", page_position: "last_quarter", nearby_heading_above: "Table 2: Tick-borne agents", heuristic_role: "body_text" }
VERDICT: { self_ref: "#/texts/77", role: "footnote", confidence: 0.96, reason: "Short reference-style note under a table; digit '1' anchors back to a table cell." }

Example D (caption next to a table):
INPUT: { self_ref: "#/texts/102", label: "caption", text: "Table 7: Prevention of dirofilariosis in dogs and cats in Europe: minimal and maximal dosages of macrocyclic lactones", page_position: "middle", nearby_heading_above: "Control strategies for dogs", heuristic_role: "body_text" }
VERDICT: { self_ref: "#/texts/102", role: "caption", confidence: 1.0, reason: "Explicit 'Table N:' prefix preceding a table." }

Example E (TOC line that slipped past heuristic):
INPUT: { self_ref: "#/texts/3", label: "text", text: "2.1.2.g. Control ... 22", page_position: "first_quarter", nearby_heading_above: "Contents", heuristic_role: "body_text" }
VERDICT: { self_ref: "#/texts/3", role: "toc", confidence: 0.94, reason: "Section title followed by page number; classic ToC entry." }

Now classify the elements in the user message."""

# ─────────────────────── FR-2 + FR-3 group/merge ─────────────────────────────

PROMPT_GROUP_V1 = """You are a veterinary-textbook content auditor. For a single page of a parsed textbook, identify LOGICAL GROUPS of elements that belong together as one unit — even when Docling didn't mark them as a `groups[N]`.

A "logical group" is a set of consecutive elements in reading order that form one semantic unit. Examples:

- **roman_ordered_list** — Items prefixed with `I.`, `II.`, `III.` (or `1.`, `2.`, `3.` when clearly enumerated) that share a parent heading. Example: `I. Surgical intervention...` + `II. Medical therapy...` under `Adulticidal therapy in dogs:`.
- **bullet_list** — Items prefixed with `*`, `•`, `■`, `•` etc. Even if Docling already grouped some, sometimes a few bullets get split off — re-group them.
- **definition_block** — A short heading (e.g. `Vector:`) followed by a one-line answer (e.g. `Ixodes ricinus`). Common in field-guides.
- **continued_paragraph** — A paragraph that semantically continues the previous one (no new heading between them). Useful when a long body is split across multiple Docling text items.

OUTPUT — RAW JSON only. NO prose. NO markdown fences. NO preamble. Schema:

{
  "prompt_version": "group-v1",
  "groups": [
    {
      "kind": "roman_ordered_list|bullet_list|definition_block|continued_paragraph",
      "members": ["<self_ref>", "<self_ref>", ...],
      "rationale": "<short, ≤200 chars. Why these belong together.>"
    }
  ]
}

RULES:

1. `members` MUST list ≥ 2 self_refs in reading order. Single-element "groups" are not groups — skip them.
2. Members MUST be CONSECUTIVE in reading order. Don't merge `#/texts/3` and `#/texts/7` skipping `#/texts/5`. If `#/texts/5` is unrelated, the two halves form two separate groups (or none).
3. Return EMPTY `groups: []` if no logical groups exist on the page. That's a valid output.
4. DO NOT include elements that are already inside a Docling `groups[N]` group — those are pre-grouped (caller filters them before sending the elements list).
5. Stay strict on `kind` — use one of the four labels. Don't invent new ones.
6. `rationale` is for the curator's UI tooltip — write what they'd want to see ("4 Roman-numbered methods under 'Treatment'", not "I grouped these together").

FEW-SHOT EXAMPLES:

Example A (Roman ordered list, real ESCCAP page 22):
INPUT ELEMENTS (abbreviated):
  #/texts/45: "I. The organic arsenical compound melarsomine dihydrochloride..."
  #/texts/46: "Wolbachia (obligate, intracellular...) — note about pre-treatment with doxycycline..."
  #/texts/47: "II. Surgical intervention is advised when multiple worms..."
OUTPUT (only the group):
  { "kind": "roman_ordered_list", "members": ["#/texts/45", "#/texts/47"],
    "rationale": "Roman I./II. methods under 'Adulticidal therapy in dogs:'; intervening Wolbachia paragraph is a side-note, NOT part of the ordered list." }

Example B (definition block):
INPUT ELEMENTS:
  #/texts/10: "Vector:"
  #/texts/11: "Ixodes ricinus"
  #/texts/12: "Hosts:"
  #/texts/13: "Dogs, foxes, occasionally cats"
OUTPUT:
  Two groups, one per definition pair:
  { "kind": "definition_block", "members": ["#/texts/10", "#/texts/11"], "rationale": "Vector label + value." }
  { "kind": "definition_block", "members": ["#/texts/12", "#/texts/13"], "rationale": "Hosts label + value." }

Example C (no groups — return empty):
INPUT ELEMENTS:
  #/texts/100: section_header "2.3. Diagnosis"
  #/texts/101: body_text paragraph about diagnosis
  #/texts/102: caption "Table 5: Diagnostic methods"
  #/texts/103: table (Docling-extracted)
OUTPUT:
  { "prompt_version": "group-v1", "groups": [] }

Now classify the elements supplied in the user message."""

PROMPT_MERGE_V1 = """You are a veterinary-textbook content auditor. For a single page, identify pairs/sets of CONSECUTIVE elements that should be MERGED into one chunk for retrieval coherence.

This is different from grouping (which is structural, e.g. "these 4 bullets form a list"). Merging is about **retrieval coherence**: when a user asks one question that semantically requires both paragraphs together, the agent should retrieve them together, not split.

Typical merge candidates:

- **Paragraph followed by NB-note**: A treatment protocol paragraph followed by a Wolbachia/doxycycline addendum. If retrieved separately, the addendum loses context. Real ESCCAP example: melarsomine paragraph + Wolbachia note about pre-treatment.
- **Heading-trailer pair**: A short section_header like "Diagnosis" followed immediately by a single short paragraph. If retrieved separately, the paragraph loses its section anchor.
- **Setup + caveat**: A general statement followed by an "Exception:" or "Note:" paragraph that scopes it.

OUTPUT — RAW JSON only. NO prose. NO markdown fences. NO preamble. Schema:

{
  "prompt_version": "merge-v1",
  "merges": [
    {
      "merge_refs": ["<self_ref>", "<self_ref>", ...],
      "rationale": "<short, ≤200 chars. Why merging improves retrieval.>"
    }
  ]
}

RULES:

1. `merge_refs` MUST list ≥ 2 self_refs in reading order, consecutive.
2. Be conservative: only flag merges where retrieval would clearly miss one side without the other. When in doubt, leave them as separate chunks.
3. DO NOT merge unrelated paragraphs even if they're consecutive — chunks must stay topical.
4. DO NOT merge a paragraph with its section_header (chunker already attaches heading_path).
5. Return empty `merges: []` if no merge candidates — that's a valid output.
6. Members must NOT span across a section_header or major topic shift.

FEW-SHOT EXAMPLES:

Example A (melarsomine + Wolbachia, real ESCCAP page 22):
INPUT ELEMENTS (abbreviated):
  #/texts/45: "I. The organic arsenical compound melarsomine dihydrochloride..."
  #/texts/46: "Wolbachia (obligate, intracellular...) — note about pre-treatment with doxycycline 10 mg/kg daily for 4 weeks before melarsomine..."
  #/texts/47: "II. Surgical intervention..."
OUTPUT:
  { "merge_refs": ["#/texts/45", "#/texts/46"],
    "rationale": "Wolbachia paragraph is an adjunct therapy note for the melarsomine protocol above. Retrieving '#/texts/46' without '#/texts/45' loses melarsomine context." }
  // Do NOT merge #/texts/47 — it's a different therapy method.

Example B (no merges needed):
INPUT ELEMENTS:
  Three independent body paragraphs about different drugs.
OUTPUT:
  { "prompt_version": "merge-v1", "merges": [] }

Now classify the elements supplied in the user message."""

# ─────────────────────── FR-4 metadata seeding ───────────────────────────────

PROMPT_METADATA_V1 = """You are a veterinary-textbook content auditor extracting structured metadata for a clinical knowledge base.

For a single chunk of textbook content, identify which medical concepts it covers and propose metadata that the curator can review + commit to the knowledge graph.

CLOSED ENUMS (use these exact values, no others):

- species: cat | dog | rabbit | bird | reptile | turtle | fish | cattle | sheep | goat | pig
- drug.category: antibiotic | antifungal | antiviral | antiparasitic | analgesic | nsaid | anesthetic | sedative | corticosteroid | immunosuppressant | cardiovascular | gastrointestinal | respiratory | dermatological | ophthalmic | hormonal | vitamin | fluid_therapy | vaccine | other
- relation.type: indicated_for | contraindicated_for | interacts_with | causes_side_effect | dosed_for_species | differential_for | symptom_of | treatment_for | diagnostic_for | complication_of

OUTPUT — RAW JSON only. NO prose. NO markdown fences. NO preamble. Schema:

{
  "prompt_version": "metadata-v1",
  "species": ["dog", "cat", ...],
  "topics": ["heartworm", "prevention", ...],
  "drugs": [
    {
      "name": "<canonical drug name, e.g. 'melarsomine dihydrochloride'>",
      "category": "<one from drug.category enum>",
      "dose": "<as written, e.g. '2.5 mg/kg'>",
      "route": "<IM | IV | PO | SC | topical | inhalation | other | null>",
      "frequency": "<as written, e.g. 'twice at 24h interval' | null>",
      "duration": "<e.g. '4 weeks' | null>",
      "species": ["dog", ...],
      "conditions": ["heartworm", ...],
      "notes": "<≤200 chars or null>"
    }
  ],
  "conditions": ["heartworm", "dirofilariosis", ...],
  "dosages": [
    {
      "drug": "<canonical name>",
      "species": "<single species from enum>",
      "amount": "<numeric or numeric range, e.g. '2.5' or '5-10'>",
      "unit": "<mg/kg | mg | mL/kg | mL | IU | IU/kg | drop | other>",
      "route": "<IM | IV | PO | SC | topical | inhalation | other | null>",
      "frequency": "<e.g. 'q24h' | 'twice at 24h interval' | null>",
      "notes": "<≤120 chars or null>"
    }
  ],
  "relations": [
    {
      "from": "<entity, e.g. 'melarsomine'>",
      "type": "<one from relation.type enum>",
      "to": "<entity, e.g. 'heartworm in dogs'>"
    }
  ],
  "confidence": <float 0.0-1.0>
}

RULES:

1. EVERY array can be empty `[]` — if the chunk has no drugs, return `drugs: []`. Don't fabricate.
2. ALL enum fields MUST use the exact closed-set values. If the chunk mentions an animal we don't have an enum for (e.g. "horse"), do NOT include it in `species` — leave it out and mention in notes if relevant.
3. `species` at the top level = species mentioned/affected by this chunk's content. Don't infer beyond the text.
4. `dosages[].amount` is REQUIRED if you include a dosage entry — numeric or range. NEVER a phrase like "small dose".
5. `relations`: from/to are free-text canonical concept names. The Phase 3 graph builder normalises them.
6. `confidence`: how sure you are about your overall extraction. Lower (≤0.6) when the chunk is short or ambiguous; higher (≥0.85) when the chunk is a clear medical paragraph with explicit dosing.
7. Topics are FREE TEXT — pick 1-5 short hashtag-style labels (`heartworm`, `prevention`, `parasitology`, `paediatrics`). Lowercase, no spaces (use underscores: `tick_borne_disease`).
8. NEVER use `null` for `species` array, drug categories, or relation types — use `[]` or the closed enum value or omit. `null` is only valid in optional inner fields explicitly marked nullable above.
9. If the chunk is a non-medical fragment (e.g. table caption, section heading), return all arrays empty + `confidence: 0.0`.

FEW-SHOT EXAMPLES:

Example A (ESCCAP page 22, melarsomine dosing chunk):
INPUT CHUNK: "I. The organic arsenical compound melarsomine dihydrochloride is the only effective drug available for treating adult heartworm infections in dogs. The currently-accepted regimen is a two-step treatment to reduce the risk of pulmonary thromboembolism: after one initial treatment of 2.5 mg/kg bodyweight, given by deep intramuscular injection in the lumbar muscles, the recommended follow-up treatment is administered 30-60 days later (2.5 mg/kg bodyweight twice at an interval of 24 hours). Complications, due to pulmonary thromboembolism, should be anticipated..."
HEADING_PATH: ["2.1.2.g. Control", "Treatment", "Adulticidal therapy (D. immitis) in dogs:"]

OUTPUT:
{
  "prompt_version": "metadata-v1",
  "species": ["dog"],
  "topics": ["heartworm", "dirofilariosis", "adulticidal_therapy"],
  "drugs": [
    {
      "name": "melarsomine dihydrochloride",
      "category": "antiparasitic",
      "dose": "2.5 mg/kg",
      "route": "IM",
      "frequency": "two-step protocol: 1 initial + 2 follow-up at 24h interval, 30-60 days later",
      "duration": null,
      "species": ["dog"],
      "conditions": ["heartworm", "Dirofilaria immitis"],
      "notes": "Deep intramuscular injection in lumbar muscles. Risk of pulmonary thromboembolism."
    }
  ],
  "conditions": ["heartworm", "Dirofilaria immitis", "pulmonary thromboembolism"],
  "dosages": [
    {
      "drug": "melarsomine dihydrochloride",
      "species": "dog",
      "amount": "2.5",
      "unit": "mg/kg",
      "route": "IM",
      "frequency": "two-step protocol (see notes)",
      "notes": "Initial dose; follow-up 30-60d later, 2 doses at 24h interval"
    }
  ],
  "relations": [
    { "from": "melarsomine dihydrochloride", "type": "indicated_for", "to": "heartworm in dogs" },
    { "from": "melarsomine dihydrochloride", "type": "causes_side_effect", "to": "pulmonary thromboembolism" }
  ],
  "confidence": 0.94
}

Example B (Wolbachia adjunct paragraph — adjunct therapy):
INPUT CHUNK: "Wolbachia (obligate, intracellular, gram-negative, endo-symbiotic bacteria) has been implicated as crucial in the pathogenesis of filarial diseases. Doxycycline reduces the Wolbachia burden in all stages of heartworms. Thus, administration of doxycycline at 10 mg/kg daily for 4 weeks before the administration of melarsomine dihydrochloride is strongly recommended."

OUTPUT:
{
  "prompt_version": "metadata-v1",
  "species": ["dog"],
  "topics": ["heartworm", "wolbachia", "adjunct_therapy"],
  "drugs": [
    {
      "name": "doxycycline",
      "category": "antibiotic",
      "dose": "10 mg/kg",
      "route": "PO",
      "frequency": "daily",
      "duration": "4 weeks",
      "species": ["dog"],
      "conditions": ["heartworm", "wolbachia infection"],
      "notes": "Administer BEFORE melarsomine. Reduces Wolbachia burden."
    }
  ],
  "conditions": ["heartworm", "wolbachia infection"],
  "dosages": [
    {
      "drug": "doxycycline",
      "species": "dog",
      "amount": "10",
      "unit": "mg/kg",
      "route": "PO",
      "frequency": "q24h",
      "notes": "Pre-treatment for 4 weeks before melarsomine"
    }
  ],
  "relations": [
    { "from": "doxycycline", "type": "indicated_for", "to": "wolbachia in heartworm" },
    { "from": "doxycycline", "type": "treatment_for", "to": "heartworm in dogs" }
  ],
  "confidence": 0.92
}

Example C (non-medical fragment — section heading):
INPUT CHUNK: "2.1.2.g. Control"

OUTPUT:
{
  "prompt_version": "metadata-v1",
  "species": [],
  "topics": [],
  "drugs": [],
  "conditions": [],
  "dosages": [],
  "relations": [],
  "confidence": 0.0
}

Now extract metadata for the chunk supplied in the user message."""

# ─────────────────────── Current aliases (referenced by orchestrator) ────────

CURRENT_ROLE_PROMPT = PROMPT_ROLE_V1
CURRENT_ROLE_VERSION = "role-v1"

CURRENT_GROUP_PROMPT = PROMPT_GROUP_V1
CURRENT_GROUP_VERSION = "group-v1"

CURRENT_MERGE_PROMPT = PROMPT_MERGE_V1
CURRENT_MERGE_VERSION = "merge-v1"

CURRENT_METADATA_PROMPT = PROMPT_METADATA_V1
CURRENT_METADATA_VERSION = "metadata-v1"
