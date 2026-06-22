"""Phase 5 Sprint 4.5 — LLM curator overlay applied during chunking.

This module reads the LLM curator's verdicts/hints stored in
``parse_pages.element_overrides`` (role verdicts) +
``parse_pages.llm_merge_hints`` + ``parse_pages.llm_group_hints``, and
mutates a freshly-loaded ``parsed.raw_json`` to reflect them BEFORE
the chunker runs.

Why a separate module: chunker (``chunk_document.py``) stays a pure
function of ``raw_json``. LLM overlay logic lives here so:
  * existing chunker tests continue to work without LLM knowledge;
  * overlay logic isolated and tested independently;
  * non-LLM ingest path (chunker called from a script) bypasses overlay
    cleanly by not invoking ``apply_llm_overlays_inplace``.

What gets applied (Sprint 4.5 pivot — LLM-authoritative):

1. **Role verdicts** (FR-1) with ``confidence >= LLM_AUTO_APPLY_THRESHOLD``
   override ``content_role`` on the item — so the chunker's existing META
   filter respects the LLM decision. Curator override wins if set.

2. **Merge hints** (FR-3) and **group hints** (FR-2) are applied UNIFORMLY:
   members' texts are concatenated into the first member; other members
   marked ``reviewer_replaced_by=first.self_ref`` (existing walker pattern
   already skips replaced items).

3. **Audit trail**: first member of each merged group gets
   ``applied_llm_hints: ["merge", "roman_ordered_list", ...]`` so the
   chunks-review UI can render an indicator.

INV-9 (preserved):
  * Curator override (``reviewer_override=True`` set via manual toggle or
    type-change) wins over LLM — overlay skips those items.
  * Approve gates (parse_approved, validation_status=approved) untouched.
  * Cost-gate principle untouched (this module reads stored verdicts,
    never invokes Bedrock).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vetdoc.infrastructure.db.models import ParsePageORM
from vetdoc.infrastructure.parsers.table_render import render_table_to_markdown

logger = logging.getLogger(__name__)


# Per spec §FR-1 (Sprint 4.5 pivot). LLM verdict auto-applied when
# confidence ≥ this threshold. Below → heuristic fallback used.
# Lock the value here so future tuning sweeps the threshold via a single
# constant edit (with a regression test bumping the threshold up/down).
LLM_AUTO_APPLY_THRESHOLD: float = 0.85


@dataclass
class _MergeHint:
    """One LLM-suggested set of refs to combine into a single chunk."""
    page_no: int
    member_refs: list[str]
    kind: str  # "merge" | "roman_ordered_list" | "bullet_list" | ...
    rationale: str | None = None


@dataclass
class _RoleVerdict:
    """One LLM role verdict for a single element."""
    self_ref: str
    llm_role: str
    confidence: float
    heuristic_role: str | None = None


@dataclass
class LLMOverlay:
    """All LLM advice collected for a document. Empty when no LLM pass
    has run (overlay applies cleanly as no-op)."""
    merge_hints: list[_MergeHint] = field(default_factory=list)
    group_hints: list[_MergeHint] = field(default_factory=list)  # same shape as merge
    role_verdicts: list[_RoleVerdict] = field(default_factory=list)

    @property
    def has_any(self) -> bool:
        return bool(self.merge_hints or self.group_hints or self.role_verdicts)


# ─────────────────────── DB loaders ─────────────────────────────────────────


async def load_llm_overlay(
    session: AsyncSession, document_id: UUID,
) -> LLMOverlay:
    """Read every LLM-stored hint/verdict for a document from
    ``parse_pages`` rows. Returns an ``LLMOverlay`` ready to pass to
    ``apply_llm_overlays_inplace``.

    Safe to call when no LLM pass has run — returns empty overlay.
    """
    rows = (
        await session.execute(
            select(ParsePageORM)
            .where(ParsePageORM.document_id == document_id)
            .order_by(ParsePageORM.page_number)
        )
    ).scalars().all()

    overlay = LLMOverlay()
    for page in rows:
        # ── merge hints ─────────────────────────────────────────
        mh = page.llm_merge_hints or {}
        for entry in mh.get("merges") or []:
            refs = entry.get("merge_refs") or []
            if len(refs) >= 2:
                overlay.merge_hints.append(_MergeHint(
                    page_no=page.page_number,
                    member_refs=list(refs),
                    kind="merge",
                    rationale=entry.get("rationale"),
                ))

        # ── group hints ─────────────────────────────────────────
        gh = page.llm_group_hints or {}
        for entry in gh.get("groups") or []:
            refs = entry.get("members") or []
            if len(refs) >= 2:
                overlay.group_hints.append(_MergeHint(
                    page_no=page.page_number,
                    member_refs=list(refs),
                    kind=entry.get("kind") or "group",
                    rationale=entry.get("rationale"),
                ))

        # ── role verdicts (from element_overrides) ──────────────
        for ov in page.element_overrides or []:
            if ov.get("override_type") != "llm_verdict":
                continue
            if ov.get("verdict_kind") != "role":
                continue
            self_ref = ov.get("element_self_ref")
            llm_role = ov.get("llm_role")
            conf = ov.get("llm_confidence")
            if not (self_ref and llm_role and isinstance(conf, (int, float))):
                continue
            overlay.role_verdicts.append(_RoleVerdict(
                self_ref=self_ref,
                llm_role=llm_role,
                confidence=float(conf),
                heuristic_role=ov.get("heuristic_role"),
            ))

    return overlay


# ─────────────────────── overlay application ────────────────────────────────


def apply_llm_overlays_inplace(
    raw: dict[str, Any],
    overlay: LLMOverlay,
    *,
    threshold: float = LLM_AUTO_APPLY_THRESHOLD,
) -> dict[str, int]:
    """Mutate ``raw`` (parsed.json shape) to apply LLM verdicts + hints.

    Steps:
      1. Role auto-flip: for each role verdict ≥ threshold AND no
         ``reviewer_override`` set → overwrite item's ``content_role``.
      2. Combine merges + groups: members joined; siblings marked
         ``reviewer_replaced_by=first.self_ref`` so walker skips them.

    Returns a dict of counters for logging / smoke tests:
      ``{"roles_flipped": N, "merges_applied": M, "groups_applied": K}``.

    No-op when ``overlay.has_any`` is False (chunker sees unchanged raw).
    """
    counts = {"roles_flipped": 0, "merges_applied": 0, "groups_applied": 0,
              "hints_skipped_missing_member": 0,
              "hints_skipped_curator_override": 0,
              # Sprint 4.6 D-15: overlap with already-applied hint.
              "hints_skipped_overlap": 0,
              # Sprint 4.6.1 D-16: smaller hint subsumed by larger one.
              "hints_skipped_subsumed": 0,
              # Sprint 4.6.1 D-17: hint includes a table/picture — chunker
              # handles caption + footnote inlining natively, better than
              # overlay's text-concat approach.
              "hints_skipped_table_or_picture": 0}

    if not overlay.has_any:
        return counts

    # Build self_ref → item lookup across all pools.
    item_by_ref: dict[str, dict] = {}
    for pool_name in ("texts", "tables", "pictures", "groups"):
        for item in raw.get(pool_name) or []:
            sr = item.get("self_ref")
            if sr:
                item_by_ref[sr] = item

    # ── 1. Role verdicts (auto-flip content_role) ─────────────────
    for verdict in overlay.role_verdicts:
        if verdict.confidence < threshold:
            continue
        item = item_by_ref.get(verdict.self_ref)
        if item is None:
            continue
        # Curator override wins: skip auto-flip if curator explicitly
        # set type/inclusion. ``reviewer_override`` flag = curator
        # touched this element (set by /elements/{i}/type or /inclusion).
        if item.get("reviewer_override"):
            counts["hints_skipped_curator_override"] += 1
            continue
        # Curator explicit inclusion toggle is enough to skip auto-flip
        # of the upstream role (their toggle implies their intent).
        if item.get("reviewer_include_in_chunks") is not None:
            counts["hints_skipped_curator_override"] += 1
            continue
        # Apply: overwrite content_role with LLM's.
        old_role = item.get("content_role")
        item["content_role"] = verdict.llm_role
        item["llm_auto_applied_role"] = True
        item["llm_auto_applied_from_role"] = old_role
        counts["roles_flipped"] += 1

    # ── 2. Combine merges + groups (uniform handling) ─────────────
    # Both kinds combine member texts into the first member and mark
    # siblings as replaced. Reasoning: chunking-wise, both
    # "merge_hints" and "group_hints" mean "treat these elements
    # as one chunk".
    #
    # Sprint 4.6 D-15: any element referenced by an EARLIER applied
    # hint is "claimed" — re-applying a second hint over the same
    # element creates dangling `reviewer_replaced_by` chains the
    # walker can't resolve, silently losing entire sections. Drop the
    # later hint with counter `hints_skipped_overlap`. Order:
    # groups first (typically longer + structurally stronger — they
    # encode reading-order multi-paragraph blocks), then merges
    # (typically pair-wise heading-anchor or caption-binding). On
    # conflict, the more structural unit wins.
    all_combinations = (
        [(h, "groups_applied") for h in overlay.group_hints] +
        [(h, "merges_applied") for h in overlay.merge_hints]
    )

    # Sprint 4.6.1 D-16: drop hints whose members are a strict subset of
    # ANOTHER hint's members. The smaller one would otherwise claim its
    # subset first and the larger one would lose. Page 5 case: merge
    # [21..26] ⊃ group [22..26] — without subsumption, group fires first
    # and merge gets dropped → intro paragraph orphaned. Equal sets:
    # drop one (iteration-order, either fine).
    subsumed = set()
    for i, (hint_a, _) in enumerate(all_combinations):
        if i in subsumed:
            continue
        a_set = set(hint_a.member_refs)
        for j, (hint_b, _) in enumerate(all_combinations):
            if i == j or j in subsumed:
                continue
            b_set = set(hint_b.member_refs)
            if a_set < b_set:  # proper subset
                subsumed.add(i)
                break
            if a_set == b_set and i > j:  # equal — keep first
                subsumed.add(i)
                break
    if subsumed:
        counts["hints_skipped_subsumed"] = len(subsumed)
        all_combinations = [
            ec for k, ec in enumerate(all_combinations) if k not in subsumed
        ]

    claimed_refs: set[str] = set()
    for hint, counter_key in all_combinations:
        refs = hint.member_refs
        items = [item_by_ref.get(r) for r in refs]
        if any(i is None for i in items):
            counts["hints_skipped_missing_member"] += 1
            continue
        # Skip if curator already overrode any member (their intent wins).
        if any(i.get("reviewer_override") for i in items):
            counts["hints_skipped_curator_override"] += 1
            continue
        # Sprint 4.6.1 D-17: skip hints that include a table or picture.
        # The chunker's native ``tables``/``pictures`` branches do the
        # right thing structurally — resolve caption via
        # ``item.captions[]``, fold footnotes via
        # ``collect_footnotes_for_table`` + ``render_table_to_markdown``,
        # emit ``type=image_caption`` chunks per figure. Overlay's text-
        # concat approach competes with that and creates LangChain-
        # splitter-orphaned "Table 1: Overview" 41-char fragments
        # (ESCCAP GL3 page 5/11 evidence).
        if any(_is_table_or_picture_ref(r) for r in refs):
            counts["hints_skipped_table_or_picture"] += 1
            continue
        # D-15: skip when ANY member is already claimed by a previous
        # hint. Covers (a) partial overlap (page 15 merge[188,189] vs
        # group[189..193]) and (b) full redundancy (page 12 merge and
        # group with identical members).
        if any(r in claimed_refs for r in refs):
            counts["hints_skipped_overlap"] += 1
            continue

        first = items[0]
        # D-14 fix: render table-kind members through
        # render_table_to_markdown so the table body materialises into
        # the combined chunk. Without this, ``i.get("text")`` returns
        # empty for Docling tables (content lives in data.table_cells)
        # and the table body is silently lost in caption+table merges.
        member_texts = [_render_member_text(i) for i in items]
        member_texts = [t for t in member_texts if t]
        combined = "\n\n".join(member_texts)
        first["text"] = combined

        # Audit fields: keep original refs + kind list for chunks-review UI.
        first.setdefault("applied_llm_hints", []).append(hint.kind)
        first["llm_combined_from"] = list(refs)
        if hint.rationale:
            first.setdefault("llm_combined_rationale", []).append(hint.rationale)

        # Mark siblings replaced — walker.walk_pages already skips them
        # via the existing reviewer_replaced_by check (Phase 1 region-hint
        # pattern).
        first_ref = first.get("self_ref")
        for other in items[1:]:
            other["reviewer_replaced_by"] = first_ref
            other["llm_combined_into"] = first_ref
            # Sprint 4.6 D-13/D-14 follow-up: when a replaced table/picture
            # used to own ``first`` as its caption (via Docling's
            # ``captions: [{$ref: <first_ref>}]`` link), break that
            # ownership. Otherwise the chunker's caption-owned filter
            # would still hide ``first`` as a standalone chunk — but
            # the table is gone (replaced) and ``first`` IS the canonical
            # combined chunk. Without this, ESCCAP GL3 page 11 Table 5
            # caption was lost (chunker thought "the table will absorb
            # it", but the table is replaced → zero chunks).
            other_caps = other.get("captions") or []
            if other_caps and first_ref:
                other["captions"] = [
                    c for c in other_caps
                    if (c or {}).get("$ref") != first_ref
                ]
            # Same defence-in-depth for `children`: Docling sometimes
            # stores caption refs in pictures[*].children (a layout-
            # analyzer artifact when a picture wraps its caption). The
            # walker treats children as "consumed" and orphan-skips
            # them — so a host caption stays hidden. Drop the host ref
            # from any replaced item's children. ESCCAP GL3 pages 12 +
            # 13 (Figures 2a/2b) lost their captions this way until
            # this carve-out landed.
            other_children = other.get("children") or []
            if other_children and first_ref:
                other["children"] = [
                    c for c in other_children
                    if (c or {}).get("$ref") != first_ref
                ]

        # D-15: claim every member of this applied hint so subsequent
        # hints can't overlap.
        claimed_refs.update(refs)

        counts[counter_key] += 1

    return counts


def _is_table_or_picture_ref(self_ref: str) -> bool:
    """Sprint 4.6.1 D-17: identify refs that the chunker's native
    table/picture branches handle better than the overlay's text-concat.
    Refs look like ``#/tables/N`` or ``#/pictures/N``."""
    if not isinstance(self_ref, str) or not self_ref.startswith("#/"):
        return False
    kind = self_ref.removeprefix("#/").split("/", 1)[0]
    return kind in ("tables", "pictures")


def _render_member_text(item: dict) -> str:
    """Materialise an element's text for merge concatenation.

    For Docling text items, the ``text`` field carries the content
    directly. For tables, ``text`` is always empty — the cells live in
    ``data.table_cells`` and need ``render_table_to_markdown()`` to
    produce a GFM grid. Pictures are returned as their (already-
    resolved) ``text`` field if non-empty (caption_text path); else
    empty.

    Sprint 4.6 D-14 fix. Before this, caption+table merges produced
    chunks containing only the caption — entire table body lost.
    """
    sr = item.get("self_ref", "")
    kind = sr.removeprefix("#/").split("/", 1)[0] if sr.startswith("#/") else ""
    if kind == "tables":
        data = item.get("data") or {}
        rendered = render_table_to_markdown(data)
        if rendered:
            return rendered
        # Fallback: if the data shape was unrecognised, fall back to
        # the raw text (empty for Docling but defensive for other
        # parsers).
    return (item.get("text") or "").strip()
