"""Phase 3 Sprint 1 — Relations auto-tagger.

Bulk LLM extraction of typed `chunk_metadata.{drugs, conditions, relations}`
for ``validation_status='approved'`` chunks whose ``relations`` is empty.
Persists in Postgres so the Sprint 2 graph builder reads ONLY from
Postgres (single source of truth) — never re-tags during graph build.

Modeled on ``scripts/auto_tag_species.py``: sync SQLAlchemy engine, sync
boto3 Bedrock client (Haiku 4.5 + ``us.`` inference profile prefix).
Sync — not async — keeps the script + the use-case identical, and unit
tests don't need async fixtures.

Validation policy (spec.md §FR-1 / plan.md §6.2):
  - Output JSON shape MUST match ``DrugMention`` / ``ConditionMention`` /
    ``Relation`` Pydantic DTOs.
  - ``drug.category`` ∉ ``DRUG_CATEGORIES`` → downgrade to None (don't drop
    the drug — Phase 4 can refine).
  - ``relation`` ∉ ``RELATION_TYPES`` → DROP the edge (closed enum; can't
    safely guess).
  - ``condition.role`` ∉ closed set → downgrade.
  - Missing required field (name_en, role, relation triple) → DROP.
  - Empty arrays are CORRECT outputs (non-medical chunks, TOC entries).

Idempotency: by default skip chunks where ``relations`` non-empty.
``--force`` overrides.

Cost guard: estimate projected spend before processing; fail if over
``max_cost_usd``. Bedrock Haiku 4.5 pricing as of 2026-05: $1/MTok in,
$5/MTok out. Per-chunk ≈ 350 in / 400 out tokens.

Spec ref: ``specs/phase-3-graphrag-ragas/spec.md §FR-1``.
Plan ref: ``specs/phase-3-graphrag-ragas/plan.md §6``.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, text as sql_text

from vetdoc.domain.chunk_metadata import (
    ConditionMention,
    DrugMention,
    Relation,
)
from vetdoc.domain.taxonomy import (
    CONDITION_ALIASES,
    DRUG_ALIASES,
    DRUG_CATEGORIES,
    RELATION_TYPES,
    VALID_SPECIES,
    normalize_condition,
    normalize_drug,
)
from vetdoc_agent.core.taxonomy_normalize import (
    normalize_condition_dyn,
    normalize_drug_dyn,
)

logger = logging.getLogger(__name__)


# ── Constants — closed sets surfaced in the prompt ───────────────────────────


DRUG_MENTIONED_AS = ("dosage", "contraindication", "indication", "interaction", "side_effect")
CONDITION_ROLES = ("indication", "differential", "complication", "symptom")
# Phase 3 closed entity vocabulary — relations only land if both endpoints
# are one of these. Topic-as-endpoint is intentionally OUT (spec.md §6 Q11).
ENTITY_TYPES = ("drug", "condition", "species")


MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
# Per-chunk cost projection (input + output × Bedrock Haiku pricing).
COST_PER_INPUT_MTOK_USD = 1.0
COST_PER_OUTPUT_MTOK_USD = 5.0
DEFAULT_INPUT_TOKENS_PER_CHUNK = 350
DEFAULT_OUTPUT_TOKENS_PER_CHUNK = 400


_DRUG_CATEGORIES_RENDERED = ", ".join(DRUG_CATEGORIES)
_RELATION_TYPES_RENDERED = ", ".join(RELATION_TYPES)
_DRUG_MENTIONED_AS_RENDERED = ", ".join(DRUG_MENTIONED_AS)
_CONDITION_ROLES_RENDERED = ", ".join(CONDITION_ROLES)
_ENTITY_TYPES_RENDERED = ", ".join(ENTITY_TYPES)
_VALID_SPECIES_RENDERED = ", ".join(VALID_SPECIES)

# Phase 4 Sprint 1 — canonical drug/condition lists rendered into the
# prompt as a soft nudge. The LLM is told to PREFER these canonical
# names if applicable, but unknown drugs/conditions still get extracted
# as-is (Sprint 5 mining will surface them as alias suggestions later).
KNOWN_DRUGS: list[str] = sorted(set(DRUG_ALIASES.values()))
KNOWN_CONDITIONS: list[str] = sorted(set(CONDITION_ALIASES.values()))
_KNOWN_DRUGS_RENDERED = ", ".join(KNOWN_DRUGS)
_KNOWN_CONDITIONS_RENDERED = ", ".join(KNOWN_CONDITIONS)


# ── Report ──────────────────────────────────────────────────────────────────


@dataclass
class AutoTagReport:
    chunks_seen: int = 0
    chunks_processed: int = 0
    chunks_already_tagged: int = 0
    chunks_skipped_non_medical: int = 0  # empty extractions count here
    chunks_errored: int = 0
    drugs_total: int = 0
    conditions_total: int = 0
    relations_total: int = 0
    relations_dropped: int = 0
    drugs_category_downgraded: int = 0
    conditions_role_downgraded: int = 0
    in_tokens: int = 0
    out_tokens: int = 0
    cost_usd: float = 0.0
    warnings: list[str] = field(default_factory=list)
    estimated_cost_usd: float = 0.0
    coverage_percent: float = 0.0  # processed / seen

    def as_dict(self) -> dict[str, Any]:
        return {
            "chunks_seen": self.chunks_seen,
            "chunks_processed": self.chunks_processed,
            "chunks_already_tagged": self.chunks_already_tagged,
            "chunks_skipped_non_medical": self.chunks_skipped_non_medical,
            "chunks_errored": self.chunks_errored,
            "drugs_total": self.drugs_total,
            "conditions_total": self.conditions_total,
            "relations_total": self.relations_total,
            "relations_dropped": self.relations_dropped,
            "drugs_category_downgraded": self.drugs_category_downgraded,
            "conditions_role_downgraded": self.conditions_role_downgraded,
            "in_tokens": self.in_tokens,
            "out_tokens": self.out_tokens,
            "cost_usd": round(self.cost_usd, 4),
            "estimated_cost_usd": round(self.estimated_cost_usd, 4),
            "coverage_percent": round(self.coverage_percent, 1),
            "warnings_count": len(self.warnings),
        }


# ── Pure helpers — prompt + parse + cost ────────────────────────────────────


PROMPT_TEMPLATE = """You are extracting structured veterinary metadata from a textbook chunk.

Output JSON with three arrays — drugs, conditions, relations — following the schemas
below. Closed-set fields (category, mentioned_as, role, relation, from_type, to_type)
MUST use ONLY the listed values.

DRUG_CATEGORIES (drug.category — pick ONE):
  {drug_categories}

DRUG_MENTIONED_AS (drug.mentioned_as — pick ONE):
  {drug_mentioned_as}

CONDITION_ROLES (condition.role — pick ONE):
  {condition_roles}

RELATION_TYPES (relations[*].relation — pick ONE):
  {relation_types}

ENTITY_TYPES (relations[*].from_type AND relations[*].to_type — pick ONE):
  {entity_types}

ALLOWED_SPECIES (only used when from_type='species' or to_type='species'):
  {species}

KNOWN_DRUGS (prefer canonical name from this list if the chunk mentions a
recognisable drug; e.g. write "amoxicillin" not "Amoxil" or "amoxycillin"):
  {known_drugs}

KNOWN_CONDITIONS (prefer canonical name from this list if applicable; e.g.
write "urinary tract infection" not "UTI", "dirofilariasis" not "heartworm"):
  {known_conditions}

Schemas:
  drugs[]:      {{ "name_en": "<english canonical>", "name_uk": "<ukrainian or null>", "category": "<DRUG_CATEGORIES>", "mentioned_as": "<DRUG_MENTIONED_AS>" }}
  conditions[]: {{ "name_en": "<english canonical>", "name_uk": "<ukrainian or null>", "icd_vet": "<code or null>", "role": "<CONDITION_ROLES>" }}
  relations[]:  {{ "from_type": "<ENTITY_TYPES>", "from_value": "<canonical name>", "relation": "<RELATION_TYPES>", "to_type": "<ENTITY_TYPES>", "to_value": "<canonical name>", "context": "<verbatim excerpt up to 200 chars or null>" }}

Special rules:
  - For drugs: name_en REQUIRED, use the most common English name.
  - For conditions: name_en + role REQUIRED.
  - For relations: from_type/from_value/relation/to_type/to_value ALL REQUIRED.
  - relations[*].to_value/from_value MUST match a drug.name_en or condition.name_en
    from THIS chunk's drugs/conditions arrays (or be a species code from ALLOWED_SPECIES).
  - If the chunk is NOT medical content (TOC, references, image caption without
    medical info, table headers without dose data) — output {{"drugs": [], "conditions": [], "relations": []}}.
  - Do NOT invent entities not actually mentioned. Empty arrays are CORRECT, not failure.
  - Species are ALREADY tagged (see context below) — do NOT re-emit them.

Chunk metadata:
  heading_path: {heading_path}
  species (already tagged): {species_tagged}
  content_type: {content_type}

Chunk text:
{chunk_text}

Output STRICT JSON only (no preamble, no markdown fences, no commentary):"""


def build_prompt(
    text: str,
    *,
    heading_path: str = "",
    content_type: str = "",
    existing_species: list[str] | None = None,
    text_char_cap: int = 1800,
) -> str:
    body = text[:text_char_cap] + ("\n…(truncated)" if len(text) > text_char_cap else "")
    return PROMPT_TEMPLATE.format(
        drug_categories=_DRUG_CATEGORIES_RENDERED,
        drug_mentioned_as=_DRUG_MENTIONED_AS_RENDERED,
        condition_roles=_CONDITION_ROLES_RENDERED,
        relation_types=_RELATION_TYPES_RENDERED,
        entity_types=_ENTITY_TYPES_RENDERED,
        species=_VALID_SPECIES_RENDERED,
        known_drugs=_KNOWN_DRUGS_RENDERED,
        known_conditions=_KNOWN_CONDITIONS_RENDERED,
        heading_path=heading_path or "(none)",
        species_tagged=", ".join(existing_species or []) or "(none)",
        content_type=content_type or "(none)",
        chunk_text=body,
    )


# Match a balanced ```...``` markdown fence around JSON.
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


def _strip_fences(raw: str) -> str:
    """Defensive: LLM occasionally wraps JSON in ```json ... ``` despite the rule."""
    if not raw:
        return ""
    m = _FENCE_RE.search(raw)
    return m.group(1).strip() if m else raw.strip()


def parse_extraction(
    raw: str,
    *,
    engine: Engine | None = None,
) -> tuple[dict[str, list[dict]], list[str]]:
    """Parse LLM response, validate closed-sets. Pure function — no I/O.

    Returns (cleaned_dict, warnings). cleaned_dict has shape:
        {"drugs": [...], "conditions": [...], "relations": [...]}

    Per spec §FR-1 + plan §6.2 (graceful degrade policy):
      * Invalid drug.category → drug kept with category=None
      * Invalid condition.role → condition kept with role downgraded to
        "indication" (safest medical default — relevant but not authoritative)
      * Invalid relation/from_type/to_type → relation dropped entirely
      * Missing required fields → entry dropped
    """
    warnings: list[str] = []
    out: dict[str, list[dict]] = {"drugs": [], "conditions": [], "relations": []}

    if not raw or not raw.strip():
        warnings.append("empty response")
        return out, warnings

    try:
        data = json.loads(_strip_fences(raw))
    except json.JSONDecodeError as exc:
        warnings.append(f"json decode failed: {exc.msg[:80]}")
        return out, warnings

    if not isinstance(data, dict):
        warnings.append(f"top-level not a JSON object: {type(data).__name__}")
        return out, warnings

    # ── drugs ───────────────────────────────────────────────────────────────
    for drug in data.get("drugs", []) or []:
        if not isinstance(drug, dict):
            warnings.append(f"drug not a dict: {drug!r}")
            continue
        name_en = (drug.get("name_en") or "").strip()
        if not name_en:
            warnings.append(f"drug missing name_en: {drug!r}")
            continue
        # Phase 4 Sprint 1 — collapse aliases to canonical (defence-in-depth
        # if the prompt nudge didn't take). Unknown drugs pass through
        # lowercased; Sprint 5 mining will surface them as suggestions.
        # Sprint 5: overlay > static > passthrough when engine threaded in.
        name_en = (
            normalize_drug_dyn(engine, name_en) if engine is not None
            else normalize_drug(name_en)
        ) or name_en
        category = drug.get("category")
        if category and category not in DRUG_CATEGORIES:
            warnings.append(f"drug invalid category '{category}' for {name_en!r} — downgrade to None")
            category = None
        mentioned_as = drug.get("mentioned_as")
        if mentioned_as not in DRUG_MENTIONED_AS:
            warnings.append(f"drug invalid mentioned_as '{mentioned_as}' for {name_en!r} — default 'indication'")
            mentioned_as = "indication"
        out["drugs"].append({
            "name_en": name_en,
            "name_uk": (drug.get("name_uk") or "").strip() or None,
            "category": category or "other",  # Pydantic DrugMention requires str; "other" is in DRUG_CATEGORIES
            "mentioned_as": mentioned_as,
        })

    # ── conditions ──────────────────────────────────────────────────────────
    for cond in data.get("conditions", []) or []:
        if not isinstance(cond, dict):
            warnings.append(f"condition not a dict: {cond!r}")
            continue
        name_en = (cond.get("name_en") or "").strip()
        if not name_en:
            warnings.append(f"condition missing name_en: {cond!r}")
            continue
        # Phase 4 Sprint 1 — collapse aliases to canonical. Same passthrough
        # rule as drugs.
        # Sprint 5: overlay > static > passthrough when engine threaded in.
        name_en = (
            normalize_condition_dyn(engine, name_en) if engine is not None
            else normalize_condition(name_en)
        ) or name_en
        role = cond.get("role")
        if role not in CONDITION_ROLES:
            warnings.append(f"condition invalid role '{role}' for {name_en!r} — downgrade to 'indication'")
            role = "indication"
        out["conditions"].append({
            "name_en": name_en,
            "name_uk": (cond.get("name_uk") or "").strip() or None,
            "icd_vet": (cond.get("icd_vet") or "").strip() or None,
            "role": role,
        })

    # ── relations (strict — drop on any closed-enum failure) ────────────────
    for rel in data.get("relations", []) or []:
        if not isinstance(rel, dict):
            warnings.append(f"relation not a dict: {rel!r}")
            continue
        from_type = rel.get("from_type")
        to_type = rel.get("to_type")
        relation = rel.get("relation")
        from_value = (rel.get("from_value") or "").strip()
        to_value = (rel.get("to_value") or "").strip()
        if from_type not in ENTITY_TYPES:
            warnings.append(f"relation invalid from_type '{from_type}' — drop")
            continue
        if to_type not in ENTITY_TYPES:
            warnings.append(f"relation invalid to_type '{to_type}' — drop")
            continue
        if relation not in RELATION_TYPES:
            warnings.append(f"relation invalid type '{relation}' — drop")
            continue
        if not from_value or not to_value:
            warnings.append(f"relation missing endpoint values: {rel!r}")
            continue
        # Phase 4 Sprint 1 — normalize drug/condition endpoints. Species
        # are handled later by build_graph via VALID_SPECIES + normalize_species.
        if from_type == "drug":
            from_value = (
                normalize_drug_dyn(engine, from_value) if engine is not None
                else normalize_drug(from_value)
            ) or from_value
        elif from_type == "condition":
            from_value = (
                normalize_condition_dyn(engine, from_value) if engine is not None
                else normalize_condition(from_value)
            ) or from_value
        if to_type == "drug":
            to_value = (
                normalize_drug_dyn(engine, to_value) if engine is not None
                else normalize_drug(to_value)
            ) or to_value
        elif to_type == "condition":
            to_value = (
                normalize_condition_dyn(engine, to_value) if engine is not None
                else normalize_condition(to_value)
            ) or to_value
        # Verify Pydantic DTO accepts the shape (defensive — should never fail
        # at this point, but catches future schema drift).
        try:
            Relation(
                from_type=from_type,
                from_value=from_value,
                relation=relation,
                to_type=to_type,
                to_value=to_value,
                context=(rel.get("context") or None),
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"relation DTO rejected: {exc} — drop")
            continue
        out["relations"].append({
            "from_type": from_type,
            "from_value": from_value,
            "relation": relation,
            "to_type": to_type,
            "to_value": to_value,
            "context": (rel.get("context") or None),
        })

    # Defensive Pydantic round-trip on drugs / conditions too — catches typing
    # drift from the chunk_metadata DTO without us editing this file.
    out["drugs"] = [
        d for d in out["drugs"]
        if _validates_against(DrugMention, d, warnings, label="drug")
    ]
    out["conditions"] = [
        c for c in out["conditions"]
        if _validates_against(ConditionMention, c, warnings, label="condition")
    ]

    return out, warnings


def _validates_against(model_cls, obj: dict, warnings: list[str], *, label: str) -> bool:
    try:
        model_cls(**obj)
        return True
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"{label} DTO rejected: {exc}")
        return False


def estimate_cost(
    num_chunks: int,
    *,
    in_tokens_per_chunk: int = DEFAULT_INPUT_TOKENS_PER_CHUNK,
    out_tokens_per_chunk: int = DEFAULT_OUTPUT_TOKENS_PER_CHUNK,
) -> float:
    """Bedrock Haiku 4.5 pricing — input + output × MTok rate."""
    in_cost = (num_chunks * in_tokens_per_chunk / 1_000_000) * COST_PER_INPUT_MTOK_USD
    out_cost = (num_chunks * out_tokens_per_chunk / 1_000_000) * COST_PER_OUTPUT_MTOK_USD
    return in_cost + out_cost


def cost_from_tokens(in_tokens: int, out_tokens: int) -> float:
    return (in_tokens / 1_000_000) * COST_PER_INPUT_MTOK_USD + (
        out_tokens / 1_000_000
    ) * COST_PER_OUTPUT_MTOK_USD


# ── Bedrock invocation ──────────────────────────────────────────────────────


def invoke_extraction(
    bedrock_client,
    prompt: str,
    *,
    max_tokens: int = 1024,
    temperature: float = 0.0,
) -> dict[str, Any]:
    """Call Bedrock Converse API. Returns {ok, text, in_tokens, out_tokens, latency_s, error?}.

    Never raises — converts exceptions to {ok: False, error: ...} so a single
    chunk failure doesn't kill the whole batch.
    """
    t0 = time.perf_counter()
    try:
        resp = bedrock_client.converse(
            modelId=MODEL_ID,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": max_tokens, "temperature": temperature},
        )
        text_out = "".join(
            b.get("text", "")
            for b in resp.get("output", {}).get("message", {}).get("content", [])
        )
        usage = resp.get("usage", {})
        return {
            "ok": True,
            "text": text_out,
            "in_tokens": int(usage.get("inputTokens", 0)),
            "out_tokens": int(usage.get("outputTokens", 0)),
            "latency_seconds": time.perf_counter() - t0,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            "latency_seconds": time.perf_counter() - t0,
        }


# ── DB helpers (sync engine) ────────────────────────────────────────────────


_FETCH_TARGET_CHUNKS_SQL = """
SELECT
    c.id::text                                                          AS chunk_id,
    c.text,
    c.content_type::text                                                AS content_type,
    COALESCE(
        (SELECT string_agg(value::text, ' > ')
         FROM jsonb_array_elements_text(c.heading_path)),
        ''
    )                                                                   AS heading_path,
    COALESCE(cm.species, '[]'::jsonb)                                   AS species,
    jsonb_array_length(COALESCE(cm.relations, '[]'::jsonb))             AS relations_len
FROM chunks c
JOIN chunk_metadata cm ON cm.chunk_id = c.id
WHERE c.validation_status = 'approved'
  {document_clause}
  {force_clause}
ORDER BY c.index
{limit_clause}
"""


def fetch_target_chunks(
    engine: Engine,
    *,
    document_id: UUID | None = None,
    force: bool = False,
    limit: int | None = None,
) -> list[dict]:
    """Return chunks that need tagging. ``force=True`` includes already-tagged."""
    document_clause = "AND c.document_id = :doc_id" if document_id else ""
    force_clause = "" if force else "AND jsonb_array_length(COALESCE(cm.relations, '[]'::jsonb)) = 0"
    limit_clause = f"LIMIT {int(limit)}" if limit else ""

    sql = _FETCH_TARGET_CHUNKS_SQL.format(
        document_clause=document_clause,
        force_clause=force_clause,
        limit_clause=limit_clause,
    )
    params: dict[str, Any] = {}
    if document_id:
        params["doc_id"] = str(document_id)

    with engine.connect() as conn:
        rows = conn.execute(sql_text(sql), params).mappings().all()
    return [dict(row) for row in rows]


def count_already_tagged(engine: Engine, document_id: UUID | None = None) -> int:
    """How many approved chunks already have non-empty relations?"""
    doc_clause = "AND c.document_id = :doc_id" if document_id else ""
    sql = f"""
    SELECT COUNT(*) AS n
    FROM chunks c
    JOIN chunk_metadata cm ON cm.chunk_id = c.id
    WHERE c.validation_status = 'approved'
      AND jsonb_array_length(COALESCE(cm.relations, '[]'::jsonb)) > 0
      {doc_clause}
    """
    params = {"doc_id": str(document_id)} if document_id else {}
    with engine.connect() as conn:
        return int(conn.execute(sql_text(sql), params).scalar() or 0)


def persist_extraction(engine: Engine, chunk_id: str, extracted: dict[str, list[dict]]) -> None:
    """UPDATE chunk_metadata for one chunk. Preserves species (set by prior pass)."""
    with engine.begin() as conn:
        conn.execute(
            sql_text("""
                UPDATE chunk_metadata
                SET drugs      = CAST(:drugs AS jsonb),
                    conditions = CAST(:conditions AS jsonb),
                    relations  = CAST(:relations AS jsonb)
                WHERE chunk_id = CAST(:chunk_id AS uuid)
            """),
            {
                "chunk_id": chunk_id,
                "drugs": json.dumps(extracted["drugs"]),
                "conditions": json.dumps(extracted["conditions"]),
                "relations": json.dumps(extracted["relations"]),
            },
        )


# ── Orchestrator ────────────────────────────────────────────────────────────


def auto_tag_relations(
    *,
    engine: Engine,
    bedrock_client,
    document_id: UUID | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    force: bool = False,
    max_cost_usd: float = 5.0,
    on_progress=None,
) -> AutoTagReport:
    """Main Sprint 1 entry point.

    Returns ``AutoTagReport`` with counts + warnings. Never raises for
    per-chunk LLM failures (logged + counted in ``chunks_errored``).
    Raises ``RuntimeError`` if estimated cost exceeds ``max_cost_usd``
    (hard guard, NFR-2).

    ``on_progress`` — optional ``callable(i, total, row)`` for CLI display.
    """
    report = AutoTagReport()
    report.chunks_already_tagged = count_already_tagged(engine, document_id=document_id)

    rows = fetch_target_chunks(
        engine,
        document_id=document_id,
        force=force,
        limit=limit,
    )
    report.chunks_seen = len(rows)

    report.estimated_cost_usd = estimate_cost(len(rows))
    if report.estimated_cost_usd > max_cost_usd:
        raise RuntimeError(
            f"Estimated cost ${report.estimated_cost_usd:.4f} exceeds cap "
            f"${max_cost_usd:.2f} for {len(rows)} chunks. "
            f"Use --max-cost-usd to override, or --limit to reduce batch."
        )

    if dry_run:
        logger.info(
            "Dry run: would process %d chunks (est. $%.4f)",
            len(rows), report.estimated_cost_usd,
        )
        return report

    for i, row in enumerate(rows, 1):
        species_existing = _decode_species(row.get("species"))
        prompt = build_prompt(
            row["text"],
            heading_path=row["heading_path"],
            content_type=row["content_type"],
            existing_species=species_existing,
        )
        invocation = invoke_extraction(bedrock_client, prompt)
        if not invocation["ok"]:
            report.chunks_errored += 1
            report.warnings.append(f"chunk={row['chunk_id']} bedrock_error={invocation.get('error')}")
            if on_progress:
                on_progress(i, len(rows), row, status="error")
            continue

        report.in_tokens += invocation["in_tokens"]
        report.out_tokens += invocation["out_tokens"]
        report.cost_usd = cost_from_tokens(report.in_tokens, report.out_tokens)

        extracted, parse_warnings = parse_extraction(
            invocation["text"], engine=engine,
        )
        if parse_warnings:
            report.warnings.extend(f"chunk={row['chunk_id']} {w}" for w in parse_warnings)

        # downgrade / drop counters
        report.drugs_total += len(extracted["drugs"])
        report.conditions_total += len(extracted["conditions"])
        report.relations_total += len(extracted["relations"])
        for w in parse_warnings:
            if "category" in w and "downgrade" in w:
                report.drugs_category_downgraded += 1
            elif "role" in w and "downgrade" in w:
                report.conditions_role_downgraded += 1
            elif w.startswith("relation invalid") and "drop" in w:
                report.relations_dropped += 1

        is_empty = (
            not extracted["drugs"]
            and not extracted["conditions"]
            and not extracted["relations"]
        )
        if is_empty:
            report.chunks_skipped_non_medical += 1
        else:
            persist_extraction(engine, row["chunk_id"], extracted)
        report.chunks_processed += 1
        if on_progress:
            on_progress(i, len(rows), row, status="ok", extracted=extracted)

    # Coverage = processed / seen (empty extractions count as processed)
    report.coverage_percent = (
        100.0 * report.chunks_processed / report.chunks_seen if report.chunks_seen else 0.0
    )
    logger.info("AutoTag report: %s", report.as_dict())
    return report


def _decode_species(value: Any) -> list[str]:
    """Postgres jsonb may come back as list, str(json), or None."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(x) for x in value]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return [str(x) for x in parsed] if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []
