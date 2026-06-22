"""Preprocess node — language detect + filter hints + clarify check.

Pure-Python node (no LLM, no DB, no network). Reads `query` from state,
writes `query_language`, `output_language`, `species`, `drug_terms`,
`needs_clarification`.
"""

from __future__ import annotations

import logging

from vetdoc_agent.core.language import decide_output_language, detect_query_language
from vetdoc_agent.core.preprocess import (
    check_for_missing_context,
    detect_query_intent,
    extract_filter_hints,
)
from vetdoc_agent.graph.state import AgentState

logger = logging.getLogger(__name__)


def preprocess_node(state: AgentState) -> dict:
    query = state["query"]
    override = state.get("output_language_override")

    query_lang = detect_query_language(query)
    output_lang = decide_output_language(query_lang, override=override)
    hints = extract_filter_hints(query)
    needs_clarify = check_for_missing_context(query, hints)
    intent = detect_query_intent(query)

    logger.info(
        "preprocess: query_lang=%s output_lang=%s species=%s drugs=%s conditions=%s clarify=%s intent=%s",
        query_lang, output_lang, hints.species, hints.drug_terms,
        hints.condition_terms, needs_clarify, intent,
    )
    return {
        "query_language": query_lang,
        "output_language": output_lang,
        "species": hints.species,
        "drug_terms": hints.drug_terms,
        "condition_terms": hints.condition_terms,
        "needs_clarification": needs_clarify,
        "query_intent": intent,
    }
