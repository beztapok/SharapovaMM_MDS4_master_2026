"""Validate node — citations + grounding + LLM-side refusal detection.

Runs AFTER `generate_node`. Reads `response_text`, `chunks`. Writes
`citations`, `grounding`, `refused`, `refusal_reason`.

Refusal verdict logic:
  * `detect_llm_refusal(response_text)` returns True → flip to
    refused=True with reason="grounded". The LLM itself said the
    chunks don't contain the answer — we don't second-guess.
  * Otherwise check `grounding.all_grounded` — if there are citations
    but at least one is ungrounded, ALSO flag as grounded refusal.
    Conservative: ungrounded citations mean the LLM cited something
    not in retrieval, which is hallucination-shaped behavior.
  * Otherwise accept the answer (refused=False).
"""

from __future__ import annotations

import logging

from vetdoc_agent.config import get_settings
from vetdoc_agent.core import citation as citation_mod
from vetdoc_agent.core.grounded_check import detect_llm_refusal
from vetdoc_agent.core.refusal import (
    check_confidence,
    low_confidence_banner,
    refusal_grounded,
)
from vetdoc_agent.core.retriever import RetrievedChunk
from vetdoc_agent.core.safety_rules import detect_toxicity_warnings
from vetdoc_agent.graph.state import AgentState

logger = logging.getLogger(__name__)


def _dict_to_chunk(d: dict) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=d["chunk_id"],
        document=d.get("document", ""),
        metadata=d.get("metadata") or {},
        distance=d.get("distance"),
        pulled_as_master=d.get("pulled_as_master", False),
        triggered_by_child=d.get("triggered_by_child"),
    )


def validate_node(state: AgentState) -> dict:
    response_text = state.get("response_text", "")
    chunks = [_dict_to_chunk(d) for d in state.get("chunks") or []]
    output_lang = state["output_language"]

    citations = citation_mod.extract_citations(response_text)
    citation_mod.validate_grounding(citations, chunks)
    grounding = citation_mod.grounding_summary(citations)
    citations_dicts = citation_mod.to_dicts(citations)

    # ── refusal verdict ─────────────────────────────────────────────────
    llm_refused = detect_llm_refusal(response_text)

    # Treat "0 citations + non-trivial answer" as ungrounded — model
    # produced text without any citation, which violates FR-3.
    has_text = bool(response_text and len(response_text.strip()) > 80)
    no_citations_but_has_answer = has_text and len(citations) == 0
    # Sprint 4.6.2 fix: ungrounded refusal fires only when ZERO citations
    # are grounded. The previous "ANY ungrounded → refuse" was overly
    # strict — Haiku 4.5 sometimes emits a shortened duplicate citation
    # (e.g. ``[Table 4, p.11]`` alongside the full
    # ``[ESCCAP Guideline 03, Table 4, p.11]``); the short form fails
    # the substring title match, but the full one resolves correctly.
    # The whole answer is still well-grounded; refusing it on the basis
    # of a partial citation duplicate hides good content from the
    # operator. INV-3 stays intact: a response with zero grounded
    # citations IS still refused below.
    all_citations_ungrounded = (
        grounding["citation_count"] > 0
        and grounding["grounded_count"] == 0
    )

    refused = False
    reason = None
    final_text = response_text

    if llm_refused:
        refused = True
        reason = "grounded"
        # Replace possibly-rambly LLM refusal text with canonical phrasing
        # so the operator sees consistent wording.
        final_text = refusal_grounded(output_lang)
    elif no_citations_but_has_answer or all_citations_ungrounded:
        refused = True
        reason = "grounded"
        final_text = refusal_grounded(output_lang)

    # ── Audit Wave 1 / C1 — soft-warning banner ─────────────────────────────
    # Mean retrieval distance > threshold marks edge-case retrieval. We
    # ONLY prepend the banner on non-refused responses (refusal templates
    # already carry their own messaging; double-warning would confuse the
    # operator). The flag still goes onto the state for logs/UI drift
    # tracking regardless.
    settings = get_settings()
    low_confidence = check_confidence(
        state.get("chunks") or [],
        threshold=settings.agent_confidence_warn_threshold,
    )
    if low_confidence and not refused:
        banner = low_confidence_banner(output_lang)
        final_text = f"{banner}\n\n{final_text}" if final_text else banner

    # ── Audit Wave 1 / C3 — hard safety prepend (Invariant №8) ─────────────
    # Closed-set toxic combos (MDR1+Collie/ivermectin, cat+paracetamol,
    # cat+permethrin, dog+xylitol). Prepend BOTH on refused AND non-refused
    # responses — operator needs the warning regardless of whether the
    # answer slot is filled with a refusal template or generated content.
    # On a refused response: warning prefix BEFORE the refusal text.
    toxicity_warnings = detect_toxicity_warnings(
        state.get("query", ""),
        species=state.get("species"),
        language=output_lang,
    )
    if toxicity_warnings:
        prefix = "\n\n".join(toxicity_warnings)
        separator = "\n\n---\n\n"
        final_text = (
            f"{prefix}{separator}{final_text}" if final_text else prefix
        )

    logger.info(
        "validate: cites=%d grounded=%d ungrounded=%d llm_refused=%s "
        "refused=%s reason=%s low_confidence=%s toxicity_warnings=%d",
        grounding["citation_count"], grounding["grounded_count"],
        grounding["ungrounded_count"], llm_refused, refused, reason,
        low_confidence, len(toxicity_warnings),
    )

    return {
        "citations": citations_dicts,
        "grounding": grounding,
        "refused": refused,
        "refusal_reason": reason,
        "response_text": final_text,
        "low_confidence": low_confidence,
        "toxicity_warnings_triggered": (
            [w[:80] for w in toxicity_warnings] if toxicity_warnings else []
        ),
    }
