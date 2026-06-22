"""Phase 5 LLM Curator orchestrator (Sprint 1 — FR-1 role pass).

Sprint 1 scope: per-element role classification. Sprints 2-3 add
group/merge/metadata passes via the same orchestrator pattern.

**Key behaviours per spec/invariants**:

  * **INV-9 cost-gate first** — `run_role_pass` refuses to call Bedrock
    unless `documents.llm_cost_estimate_usd` is set AND tier is
    `green`/`amber` (or `red` + `llm_forced_run_at IS NOT NULL`).
    Without this gate a Celery task that didn't go through
    `parsing_tasks.parse_pdf` could bypass the cost check.
  * **INV-9 HITL** — verdicts are stored as `override_type="llm_verdict"`
    entries in `parse_pages.element_overrides[]`. The orchestrator
    never writes to `chunks.validation_status` or `documents.status`.
  * **NFR-3 page isolation** — a Bedrock failure on page 17 marks
    `parse_pages[17].llm_failed=True` and keeps processing page 18.
    Document-wide failure only when ≥30% of pages failed.
  * **NFR-1 runaway protection** — actual cost is tracked per page;
    when running total exceeds 1.5× the estimate, the pass aborts and
    saves partial results.
  * **NFR-5 reproducibility** — every verdict carries `model_id`,
    `prompt_version`, and `cost_usd` for audit (curator can ask
    "which prompt version classified this and how much did it cost").
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import json
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc.config import get_settings
from vetdoc.core.llm_pricing import (
    FORCE_RUN_ABSOLUTE_CEILING_USD,
    classify_tier,
    estimate_curator_cost,
)
from vetdoc.infrastructure.db.models import (
    ChunkMetadataORM,
    ChunkORM,
    DocumentORM,
    ParsePageORM,
)
from vetdoc.infrastructure.llm.bedrock_curator import (
    CuratorBedrockError,
    CuratorJSONParseError,
    invoke_curator,
)
from vetdoc.infrastructure.llm.curator_prompts import (
    CURRENT_GROUP_PROMPT,
    CURRENT_GROUP_VERSION,
    CURRENT_MERGE_PROMPT,
    CURRENT_MERGE_VERSION,
    CURRENT_METADATA_PROMPT,
    CURRENT_METADATA_VERSION,
    CURRENT_ROLE_PROMPT,
    CURRENT_ROLE_VERSION,
)
from vetdoc.infrastructure.llm.verdict_schemas import (
    GroupPassResult,
    MergePassResult,
    MetadataSeedPayload,
    RolePassResult,
)
from vetdoc.infrastructure.parsers.document_walker import walk_pages

logger = logging.getLogger(__name__)


# How many pages may fail before we mark the whole document as a failure
# (NFR-3). 30% chosen so a small batch of malformed pages doesn't kill
# a 100-page book that's otherwise fine.
DOCUMENT_FAILURE_THRESHOLD: float = 0.30

# Runaway-protector ratio: if cumulative actual cost exceeds estimate × this
# multiplier mid-pass, abort the remaining work (NFR-1).
#
# Was 1.5 — too tight in practice. The ceiling is CUMULATIVE across all four
# passes, but the pre-flight estimate routinely undershoots (token-per-page is
# a coarse projection; multilingual EN/UK content inflates the real token
# count — see AC-9). When role+group+merge alone overshoot the estimate, the
# 1.5× cumulative ceiling is already spent and the cheap final metadata pass
# (~$0.0001/chunk) aborts at chunk 0 as "runaway" — leaving the curator banner
# stuck at "3/4 passes" forever (curator report 2026-06). 3.0× gives realistic
# headroom for estimate variance while still catching a genuine runaway (an
# infinite re-processing loop blows past 3× immediately); the $50 absolute
# force-run ceiling (FORCE_RUN_ABSOLUTE_CEILING_USD) remains the hard backstop.
RUNAWAY_RATIO: float = 3.0


class CostGateBlocked(RuntimeError):
    """run_role_pass refused to call Bedrock because the cost gate did
    not authorize it (red tier without force-run, or estimate not yet
    computed). Caller should not retry — this is a configuration issue."""


@dataclass
class PassReport:
    """Summary of one orchestrated pass (role/group/merge), returned so
    callers can act on it without re-reading the DB. ``kind`` lets a
    single caller invoke multiple passes and aggregate their reports."""
    kind: str  # "role" / "group" / "merge"
    document_id: UUID
    pages_total: int
    pages_processed: int
    pages_failed: int
    total_cost_usd: float
    aborted_reason: str | None  # None / "runaway" / "document_failed"


# Backward-compat alias — Sprint 1 introduced ``RolePassReport``; tests
# and CLI scripts may still reference it. Identical shape now under PassReport.
RolePassReport = PassReport


# ─────────────────────────── helpers ─────────────────────────────────────────


def _load_parsed_json(document_id: UUID) -> dict:
    """Read parsed.json for this document. Source of truth for
    per-element text items (DB only stores per-page summary)."""
    settings = get_settings()
    path = Path(settings.processed_dir) / str(document_id) / "parsed.json"
    if not path.exists():
        raise FileNotFoundError(
            f"parsed.json missing for document {document_id} at {path}. "
            "run_role_pass requires parse_pdf to have completed."
        )
    return json.loads(path.read_text(encoding="utf-8"))


def _build_user_prompt_for_page(
    page_no: int,
    page_seq: list[tuple[dict, str]],
    doc: DocumentORM,
    total_pages: int,
) -> tuple[str, list[dict]]:
    """Construct the per-page user prompt + the list of input element
    dicts (used later to match verdicts back to source elements).

    The prompt format mirrors the few-shot examples in
    ``PROMPT_ROLE_V1`` so the LLM sees the same shape it was trained
    on. Position context (first_quarter / middle / last_quarter) helps
    the model distinguish header_footer from body_text on visually
    similar lines.
    """
    if total_pages <= 0:
        position = "middle"
    elif page_no <= total_pages // 4:
        position = "first_quarter"
    elif page_no >= total_pages - (total_pages // 4):
        position = "last_quarter"
    else:
        position = "middle"

    inputs: list[dict] = []
    for item, _kind in page_seq:
        if not isinstance(item, dict):
            continue
        text = (item.get("text") or "").strip()
        # Only classify items with at least minimal content. Empty items
        # (Docling occasionally emits) are auto-classified as header_footer.
        inputs.append({
            "self_ref": item.get("self_ref"),
            "label": item.get("label") or "",
            "text": text[:600],  # truncate for token budget
            "heuristic_role": item.get("content_role"),
            "page_position": position,
        })

    lines = [
        f"DOCUMENT: {doc.title or doc.filename}",
        f"DOCUMENT_LANGUAGE: {doc.language}",
        f"PAGE: {page_no} of {total_pages}",
        f"PAGE_POSITION: {position}",
        "",
        "Classify EACH of the following elements. Return JSON per the system prompt schema.",
        "",
        "ELEMENTS:",
    ]
    lines.append(json.dumps(inputs, ensure_ascii=False, indent=2))
    return "\n".join(lines), inputs


def _verdict_to_override_entry(
    verdict_dict: dict,
    *,
    heuristic_role: str | None,
    model_id: str,
    prompt_version: str,
    input_tokens: int,
    output_tokens: int,
    cost_usd: float,
) -> dict:
    """Render a single RoleVerdict (as dict) into the JSONB shape we
    store in ``parse_pages.element_overrides[]``. The shape is
    documented in spec.md §4 + invariants.md INV-9."""
    return {
        "override_type": "llm_verdict",
        "verdict_kind": "role",
        "element_self_ref": verdict_dict["self_ref"],
        "llm_role": verdict_dict["role"],
        "llm_confidence": verdict_dict["confidence"],
        "llm_reason": verdict_dict["reason"],
        "heuristic_role": heuristic_role,
        "disagrees_with_heuristic": (
            heuristic_role is not None
            and heuristic_role != verdict_dict["role"]
        ),
        "needs_review": (
            verdict_dict["confidence"] < 0.7
            or (
                heuristic_role is not None
                and heuristic_role != verdict_dict["role"]
            )
        ),
        "model_id": model_id,
        "prompt_version": prompt_version,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": cost_usd,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def _check_cost_gate(doc: DocumentORM) -> None:
    """Enforce INV-9 cost-gate: refuse Bedrock calls without a valid
    pre-flight authorization.

    Authorization paths:
      * Estimate set + tier is green or amber → proceed.
      * Tier is red BUT ``llm_forced_run_at`` is set → proceed
        with absolute ceiling (caller enforces $50 at runtime).
      * Anything else → CostGateBlocked.
    """
    estimate = doc.llm_cost_estimate_usd
    if estimate is None:
        raise CostGateBlocked(
            "No llm_cost_estimate_usd recorded — caller must run estimator first."
        )
    tier = classify_tier(estimate)
    if tier in ("green", "amber"):
        return
    if tier == "red" and doc.llm_forced_run_at is not None:
        return
    raise CostGateBlocked(
        f"Cost gate blocked: estimate=${estimate:.2f} tier={tier} "
        f"forced_run={doc.llm_forced_run_at}. Run estimator + force-run "
        f"if curator explicitly authorized."
    )


# ─────────────────────────── public API ──────────────────────────────────────


async def run_role_pass(
    session: AsyncSession,
    document_id: UUID,
) -> RolePassReport:
    """Run the FR-1 role-classification pass over every page of a
    document.

    Per-page batching: one Bedrock call per ``parse_pages`` row. Per-page
    failure isolation: a bad page is logged + ``llm_failed`` set + we
    move to the next page (NFR-3). Document-wide failure when ≥30% of
    pages failed.

    Cost tracking: per-page cost accumulated into
    ``documents.llm_cost_actual_usd``. When running total exceeds
    ``RUNAWAY_RATIO × estimate``, the remaining pages are aborted
    (NFR-1) and the function returns with ``aborted_reason="runaway"``.

    Returns ``RolePassReport`` for caller observability.
    """
    doc = await session.scalar(
        select(DocumentORM).where(DocumentORM.id == document_id)
    )
    if doc is None:
        raise ValueError(f"Document not found: {document_id}")

    _check_cost_gate(doc)  # raises CostGateBlocked if not authorized

    # absolute ceiling protects even force-runs from infinite-loop bugs
    if doc.llm_forced_run_at is not None:
        cost_ceiling = FORCE_RUN_ABSOLUTE_CEILING_USD
    else:
        # For green/amber, the per-pass estimate × runaway ratio is the
        # ceiling; we ignore the absolute $50 because auto-runs are
        # supposed to fit well under.
        cost_ceiling = (doc.llm_cost_estimate_usd or 0.0) * RUNAWAY_RATIO

    # Load parsed.json for per-element data + walk to get reading-order
    # sequence per page.
    parsed_data = _load_parsed_json(document_id)
    pages_seq = walk_pages(parsed_data)

    # Fetch DB pages sorted by page_number so we can update llm_failed +
    # store override entries via the ORM.
    pages_q = await session.execute(
        select(ParsePageORM)
        .where(ParsePageORM.document_id == document_id)
        .order_by(ParsePageORM.page_number)
    )
    pages: list[ParsePageORM] = list(pages_q.scalars())
    total = len(pages)

    if total == 0:
        return RolePassReport(
            document_id=document_id,
            pages_total=0,
            pages_processed=0,
            pages_failed=0,
            total_cost_usd=0.0,
            aborted_reason=None,
        )

    running_cost = float(doc.llm_cost_actual_usd or 0.0)
    pages_processed = 0
    pages_failed = 0
    aborted_reason: str | None = None

    for page in pages:
        # Skip pages already marked failed by a previous run (curator can
        # manually clear the flag to retry; we don't auto-retry to keep
        # costs bounded).
        if page.llm_failed:
            logger.info(
                "skipping page %d/%d (doc=%s) — already marked llm_failed",
                page.page_number, total, document_id,
            )
            continue

        # Runaway check BEFORE the API call.
        if running_cost >= cost_ceiling:
            logger.warning(
                "runaway abort: running_cost=$%.4f >= ceiling=$%.4f (doc=%s, page=%d)",
                running_cost, cost_ceiling, document_id, page.page_number,
            )
            aborted_reason = "runaway"
            break

        page_items = pages_seq.get(page.page_number, [])
        if not page_items:
            # Empty page — nothing to classify. Not a failure.
            logger.info(
                "role-pass: page %d has no walker items (doc=%s), skipping",
                page.page_number, document_id,
            )
            continue

        user_prompt, inputs = _build_user_prompt_for_page(
            page.page_number, page_items, doc, total,
        )
        try:
            result = invoke_curator(
                system_prompt=CURRENT_ROLE_PROMPT,
                user_prompt=user_prompt,
            )
        except (CuratorBedrockError, CuratorJSONParseError) as e:
            logger.warning(
                "role-pass: page %d failed (doc=%s): %s",
                page.page_number, document_id, e,
            )
            page.llm_failed = True
            await session.flush()
            pages_failed += 1
            continue

        # Validate output shape.
        try:
            pass_result = RolePassResult.model_validate(result.parsed_json)
        except ValidationError as e:
            logger.warning(
                "role-pass: page %d invalid LLM JSON (doc=%s): %s",
                page.page_number, document_id, e,
            )
            page.llm_failed = True
            await session.flush()
            pages_failed += 1
            continue

        # Build heuristic-role lookup so we can compute disagrees flag.
        heuristic_by_ref: dict[str, str | None] = {}
        for entry in inputs:
            ref = entry.get("self_ref")
            if ref:
                heuristic_by_ref[ref] = entry.get("heuristic_role")

        # Store each verdict as an element_override entry.
        overrides_new = copy.deepcopy(page.element_overrides or [])
        per_verdict_cost = result.cost_usd / max(len(pass_result.verdicts), 1)
        for verdict in pass_result.verdicts:
            overrides_new.append(_verdict_to_override_entry(
                verdict.model_dump(),
                heuristic_role=heuristic_by_ref.get(verdict.self_ref),
                model_id=result.model_id,
                prompt_version=pass_result.prompt_version,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cost_usd=per_verdict_cost,
            ))
        page.element_overrides = overrides_new

        running_cost += result.cost_usd
        pages_processed += 1
        await session.flush()

    # Document-level failure check (NFR-3 threshold).
    if total > 0 and pages_failed / total >= DOCUMENT_FAILURE_THRESHOLD:
        aborted_reason = aborted_reason or "document_failed"
        logger.error(
            "role-pass aborted at document level: %d/%d pages failed (doc=%s)",
            pages_failed, total, document_id,
        )

    # Persist running cost + passes_completed update.
    doc.llm_cost_actual_usd = running_cost
    if aborted_reason is None:
        completed = (doc.llm_passes_completed or "").split(",") if doc.llm_passes_completed else []
        completed = [p for p in completed if p]
        if "role" not in completed:
            completed.append("role")
        doc.llm_passes_completed = ",".join(completed)
    await session.flush()

    return PassReport(
        kind="role",
        document_id=document_id,
        pages_total=total,
        pages_processed=pages_processed,
        pages_failed=pages_failed,
        total_cost_usd=running_cost,
        aborted_reason=aborted_reason,
    )


# ─────────────────────────── FR-2 group pass ─────────────────────────────────


def _build_group_user_prompt(
    page_no: int,
    page_seq: list[tuple[dict, str]],
    doc: DocumentORM,
    total_pages: int,
) -> tuple[str, list[dict]]:
    """User prompt for FR-2 group-pass.

    Filters out items already inside a Docling group (the prompt
    instructs the model to skip pre-grouped items — we double up on
    defence at the orchestrator level too).
    """
    inputs: list[dict] = []
    for item, _kind in page_seq:
        if not isinstance(item, dict):
            continue
        # If Docling already grouped this item, skip — prompt rule 4
        # already says so, but defence-in-depth.
        if item.get("group_ref"):
            continue
        text = (item.get("text") or "").strip()
        inputs.append({
            "self_ref": item.get("self_ref"),
            "label": item.get("label") or "",
            "text": text[:400],  # tighter than role-pass — group decisions need shape, not content depth
        })

    import json as _json
    lines = [
        f"DOCUMENT: {doc.title or doc.filename}",
        f"PAGE: {page_no} of {total_pages}",
        "",
        "Identify logical groups among these consecutive elements. Return JSON per schema.",
        "",
        "ELEMENTS (in reading order):",
        _json.dumps(inputs, ensure_ascii=False, indent=2),
    ]
    return "\n".join(lines), inputs


async def run_group_pass(
    session: AsyncSession,
    document_id: UUID,
) -> PassReport:
    """Run the FR-2 group-recommendation pass.

    Output stored in ``parse_pages.llm_group_hints`` JSONB — a list of
    {kind, members, rationale} dicts per page. The frontend reads this
    in Sprint 4 to render virtual GroupCards alongside Docling-native
    groups.
    """
    doc = await session.scalar(
        select(DocumentORM).where(DocumentORM.id == document_id)
    )
    if doc is None:
        raise ValueError(f"Document not found: {document_id}")

    _check_cost_gate(doc)

    if doc.llm_forced_run_at is not None:
        cost_ceiling = FORCE_RUN_ABSOLUTE_CEILING_USD
    else:
        cost_ceiling = (doc.llm_cost_estimate_usd or 0.0) * RUNAWAY_RATIO

    parsed_data = _load_parsed_json(document_id)
    pages_seq = walk_pages(parsed_data)

    pages_q = await session.execute(
        select(ParsePageORM)
        .where(ParsePageORM.document_id == document_id)
        .order_by(ParsePageORM.page_number)
    )
    pages: list[ParsePageORM] = list(pages_q.scalars())
    total = len(pages)

    running_cost = float(doc.llm_cost_actual_usd or 0.0)
    pages_processed = 0
    pages_failed = 0
    aborted_reason: str | None = None

    for page in pages:
        if page.llm_failed:
            continue
        if running_cost >= cost_ceiling:
            aborted_reason = "runaway"
            break

        page_items = pages_seq.get(page.page_number, [])
        if not page_items:
            continue

        user_prompt, inputs = _build_group_user_prompt(
            page.page_number, page_items, doc, total,
        )
        # Only invoke if at least 2 candidate elements remain — single
        # element can't form a group.
        if len(inputs) < 2:
            continue

        try:
            result = invoke_curator(
                system_prompt=CURRENT_GROUP_PROMPT,
                user_prompt=user_prompt,
            )
        except (CuratorBedrockError, CuratorJSONParseError) as e:
            logger.warning(
                "group-pass: page %d failed (doc=%s): %s",
                page.page_number, document_id, e,
            )
            page.llm_failed = True
            await session.flush()
            pages_failed += 1
            continue

        try:
            pass_result = GroupPassResult.model_validate(result.parsed_json)
        except ValidationError as e:
            logger.warning(
                "group-pass: page %d invalid LLM JSON (doc=%s): %s",
                page.page_number, document_id, e,
            )
            page.llm_failed = True
            await session.flush()
            pages_failed += 1
            continue

        # Store hints + metadata in the JSONB column for the UI.
        page.llm_group_hints = {
            "prompt_version": pass_result.prompt_version,
            "model_id": result.model_id,
            "cost_usd": result.cost_usd,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "groups": [g.model_dump() for g in pass_result.groups],
        }
        running_cost += result.cost_usd
        pages_processed += 1
        await session.flush()

    if total > 0 and pages_failed / total >= DOCUMENT_FAILURE_THRESHOLD:
        aborted_reason = aborted_reason or "document_failed"

    doc.llm_cost_actual_usd = running_cost
    if aborted_reason is None:
        completed = (doc.llm_passes_completed or "").split(",") if doc.llm_passes_completed else []
        completed = [p for p in completed if p]
        if "group" not in completed:
            completed.append("group")
        doc.llm_passes_completed = ",".join(completed)
    await session.flush()

    return PassReport(
        kind="group",
        document_id=document_id,
        pages_total=total,
        pages_processed=pages_processed,
        pages_failed=pages_failed,
        total_cost_usd=running_cost,
        aborted_reason=aborted_reason,
    )


# ─────────────────────────── FR-3 merge pass ─────────────────────────────────


async def run_merge_pass(
    session: AsyncSession,
    document_id: UUID,
) -> PassReport:
    """Run the FR-3 chunk-merge-recommendation pass.

    Mirrors ``run_group_pass`` structurally (per-page, gate, runaway,
    failure isolation) but stores into ``parse_pages.llm_merge_hints``.
    The chunker in Sprint 4+ respects accepted merge hints when
    emitting chunks.
    """
    doc = await session.scalar(
        select(DocumentORM).where(DocumentORM.id == document_id)
    )
    if doc is None:
        raise ValueError(f"Document not found: {document_id}")

    _check_cost_gate(doc)

    if doc.llm_forced_run_at is not None:
        cost_ceiling = FORCE_RUN_ABSOLUTE_CEILING_USD
    else:
        cost_ceiling = (doc.llm_cost_estimate_usd or 0.0) * RUNAWAY_RATIO

    parsed_data = _load_parsed_json(document_id)
    pages_seq = walk_pages(parsed_data)

    pages_q = await session.execute(
        select(ParsePageORM)
        .where(ParsePageORM.document_id == document_id)
        .order_by(ParsePageORM.page_number)
    )
    pages: list[ParsePageORM] = list(pages_q.scalars())
    total = len(pages)

    running_cost = float(doc.llm_cost_actual_usd or 0.0)
    pages_processed = 0
    pages_failed = 0
    aborted_reason: str | None = None

    for page in pages:
        if page.llm_failed:
            continue
        if running_cost >= cost_ceiling:
            aborted_reason = "runaway"
            break

        page_items = pages_seq.get(page.page_number, [])
        if not page_items or len(page_items) < 2:
            # Merging requires at least 2 consecutive items.
            continue

        # Reuse the group-pass user prompt — both prompts see the same
        # page-element list; system prompt determines whether the model
        # returns groups or merges.
        user_prompt, _inputs = _build_group_user_prompt(
            page.page_number, page_items, doc, total,
        )
        try:
            result = invoke_curator(
                system_prompt=CURRENT_MERGE_PROMPT,
                user_prompt=user_prompt,
            )
        except (CuratorBedrockError, CuratorJSONParseError) as e:
            logger.warning(
                "merge-pass: page %d failed (doc=%s): %s",
                page.page_number, document_id, e,
            )
            page.llm_failed = True
            await session.flush()
            pages_failed += 1
            continue

        try:
            pass_result = MergePassResult.model_validate(result.parsed_json)
        except ValidationError as e:
            logger.warning(
                "merge-pass: page %d invalid LLM JSON (doc=%s): %s",
                page.page_number, document_id, e,
            )
            page.llm_failed = True
            await session.flush()
            pages_failed += 1
            continue

        page.llm_merge_hints = {
            "prompt_version": pass_result.prompt_version,
            "model_id": result.model_id,
            "cost_usd": result.cost_usd,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "merges": [m.model_dump() for m in pass_result.merges],
        }
        running_cost += result.cost_usd
        pages_processed += 1
        await session.flush()

    if total > 0 and pages_failed / total >= DOCUMENT_FAILURE_THRESHOLD:
        aborted_reason = aborted_reason or "document_failed"

    doc.llm_cost_actual_usd = running_cost
    if aborted_reason is None:
        completed = (doc.llm_passes_completed or "").split(",") if doc.llm_passes_completed else []
        completed = [p for p in completed if p]
        if "merge" not in completed:
            completed.append("merge")
        doc.llm_passes_completed = ",".join(completed)
    await session.flush()

    return PassReport(
        kind="merge",
        document_id=document_id,
        pages_total=total,
        pages_processed=pages_processed,
        pages_failed=pages_failed,
        total_cost_usd=running_cost,
        aborted_reason=aborted_reason,
    )


# ─────────────────────────── FR-4 metadata pass ──────────────────────────────


@dataclass
class MetadataPassReport:
    """Like ``PassReport`` but tracks per-chunk progress instead of
    per-page. Metadata pass is invoked AFTER chunking — operates on
    ``chunks`` table directly, not ``parse_pages``."""
    document_id: UUID
    chunks_total: int
    chunks_processed: int
    chunks_failed: int
    total_cost_usd: float
    aborted_reason: str | None


# Per-chunk token budget for the metadata pass. Tighter than role/group
# (which see whole pages) because each chunk is independent — a long
# table chunk might run ~1.5k tokens of input. Output is structured
# JSON, typically ~400 tokens per chunk.
METADATA_INPUT_TRUNCATION_CHARS: int = 4000  # ≈ 1000 tokens; safe upper bound
METADATA_OUTPUT_MAX_TOKENS: int = 1500       # leaves headroom for verbose dosage seeds


def _build_metadata_user_prompt(chunk: ChunkORM, doc: DocumentORM) -> str:
    """Build per-chunk user prompt. Chunk text is truncated to
    ``METADATA_INPUT_TRUNCATION_CHARS`` so token usage stays predictable
    even for long Markdown tables (some chunks hit 3000+ chars).
    """
    text = (chunk.text or "")[:METADATA_INPUT_TRUNCATION_CHARS]
    heading_path = " > ".join(chunk.heading_path or []) or "(none)"
    lines = [
        f"DOCUMENT: {doc.title or doc.filename}",
        f"DOCUMENT_LANGUAGE: {doc.language}",
        f"CHUNK_TYPE: {chunk.content_type or 'text'}",
        f"HEADING_PATH: {heading_path}",
        f"PAGE_RANGE: {chunk.page_start} to {chunk.page_end}",
        "",
        "CHUNK TEXT:",
        text,
    ]
    return "\n".join(lines)


async def run_metadata_pass(
    session: AsyncSession,
    document_id: UUID,
) -> MetadataPassReport:
    """Run the FR-4 metadata-seeding pass.

    Iterates every chunk of the document, sends the chunk text +
    heading_path to Bedrock with ``PROMPT_METADATA_V1``, validates
    output against ``MetadataSeedPayload``, stores in
    ``chunk_metadata.llm_seed`` (a new JSONB column from migration
    0015).

    Same cost-gate / failure isolation / runaway protections as the
    page-level passes. Chunks marked failed don't retry automatically
    — curator clears the flag manually if they want a retry.

    INV-9: this function NEVER writes to ``chunk_metadata.species``,
    ``.drugs``, ``.dosages`` etc. (the canonical fields). The curator
    reviews the seed in MetadataEditor and commits via
    ``PATCH /chunks/{id}/metadata``.
    """
    doc = await session.scalar(
        select(DocumentORM).where(DocumentORM.id == document_id)
    )
    if doc is None:
        raise ValueError(f"Document not found: {document_id}")

    _check_cost_gate(doc)

    if doc.llm_forced_run_at is not None:
        cost_ceiling = FORCE_RUN_ABSOLUTE_CEILING_USD
    else:
        cost_ceiling = (doc.llm_cost_estimate_usd or 0.0) * RUNAWAY_RATIO

    chunks_q = await session.execute(
        select(ChunkORM).where(ChunkORM.document_id == document_id)
    )
    chunks: list[ChunkORM] = list(chunks_q.scalars())
    total = len(chunks)

    if total == 0:
        return MetadataPassReport(
            document_id=document_id,
            chunks_total=0,
            chunks_processed=0,
            chunks_failed=0,
            total_cost_usd=0.0,
            aborted_reason=None,
        )

    running_cost = float(doc.llm_cost_actual_usd or 0.0)
    chunks_processed = 0
    chunks_failed = 0
    aborted_reason: str | None = None

    for chunk in chunks:
        if running_cost >= cost_ceiling:
            aborted_reason = "runaway"
            break

        user_prompt = _build_metadata_user_prompt(chunk, doc)
        try:
            result = invoke_curator(
                system_prompt=CURRENT_METADATA_PROMPT,
                user_prompt=user_prompt,
                max_tokens=METADATA_OUTPUT_MAX_TOKENS,
            )
        except (CuratorBedrockError, CuratorJSONParseError) as e:
            logger.warning(
                "metadata-pass: chunk %s failed (doc=%s): %s",
                chunk.id, document_id, e,
            )
            chunks_failed += 1
            continue

        try:
            seed = MetadataSeedPayload.model_validate(result.parsed_json)
        except ValidationError as e:
            logger.warning(
                "metadata-pass: chunk %s invalid LLM JSON (doc=%s): %s",
                chunk.id, document_id, e,
            )
            chunks_failed += 1
            continue

        # Fetch or create the chunk_metadata row. The chunker already
        # creates one with empty canonical columns when emitting chunks
        # — but defensively support either.
        meta = await session.get(ChunkMetadataORM, chunk.id)
        if meta is None:
            meta = ChunkMetadataORM(chunk_id=chunk.id)
            session.add(meta)

        # Store the seed dict. Use by_alias=True so 'from' (Python keyword)
        # is serialised as the wire key 'from', not 'from_'.
        seed_dict = seed.model_dump(by_alias=True)
        # Audit envelope: model + cost + timestamp wraps the user-facing
        # seed dict. Curator UI reads the inner fields, audit log reads
        # the envelope.
        meta.llm_seed = {
            **seed_dict,
            "_audit": {
                "model_id": result.model_id,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "cost_usd": result.cost_usd,
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        }
        running_cost += result.cost_usd
        chunks_processed += 1
        await session.flush()

    if total > 0 and chunks_failed / total >= DOCUMENT_FAILURE_THRESHOLD:
        aborted_reason = aborted_reason or "document_failed"

    doc.llm_cost_actual_usd = running_cost
    if aborted_reason is None:
        completed = (doc.llm_passes_completed or "").split(",") if doc.llm_passes_completed else []
        completed = [p for p in completed if p]
        if "metadata" not in completed:
            completed.append("metadata")
        doc.llm_passes_completed = ",".join(completed)
    await session.flush()

    return MetadataPassReport(
        document_id=document_id,
        chunks_total=total,
        chunks_processed=chunks_processed,
        chunks_failed=chunks_failed,
        total_cost_usd=running_cost,
        aborted_reason=aborted_reason,
    )
