"""Query language detection + output language decision per FR-4.

Asymmetric policy (spec.md FR-4):
  - Input: ANY language (logged for analytics).
  - Output: closed set {"uk", "en"} only — RU/PL/DE/etc inputs default to UA.

We use `langdetect` for the input side (multi-language coverage) plus a
fast Cyrillic-only-letter heuristic to break UA vs RU ties (langdetect
sometimes flips between them on short queries).
"""

from __future__ import annotations

import logging
import re
from typing import Literal

from langdetect import DetectorFactory, LangDetectException, detect

logger = logging.getLogger(__name__)

# Make langdetect deterministic — same input → same result.
DetectorFactory.seed = 0

# Ukrainian-only Cyrillic letters that don't exist in Russian. Their
# presence is a 100% signal for UA.
_UA_ONLY = re.compile(r"[іїєҐґ]", re.UNICODE)
# Russian-only letters (not in UA alphabet).
_RU_ONLY = re.compile(r"[ёъыэ]", re.IGNORECASE | re.UNICODE)
_CYRILLIC = re.compile(r"[а-яА-Я]", re.UNICODE)

OutputLang = Literal["uk", "en"]


def detect_query_language(text: str) -> str:
    """Best-effort ISO-639 (2-letter) code for the input query.

    Falls back to "und" (undetermined) on detector failure or empty text.
    Logged into agent_queries.query_lang for analytics — does NOT drive
    response language (see decide_output_language for that).
    """
    if not text or not text.strip():
        return "und"

    # UA-only letters override everything — langdetect is shaky on
    # short cyrillic queries.
    if _UA_ONLY.search(text):
        return "uk"

    try:
        code = detect(text)
    except LangDetectException as exc:
        logger.warning("langdetect failed on %r: %s", text[:40], exc)
        return "und"

    # langdetect uses "uk" for Ukrainian, "ru" for Russian — our codes match.
    return code


def decide_output_language(
    query_language: str, *, override: OutputLang | None = None,
) -> OutputLang:
    """Map query language → response language per FR-4 closed set.

    Rules:
      * Explicit `override` (from request header / query param) wins —
        operator can force EN even on UA query (e.g. internal QA).
      * `query_language == "uk"` → respond in UA.
      * `query_language == "en"` → respond in EN.
      * Everything else (RU/PL/DE/und/...) → respond in UA (default
        target = Ukrainian clinic).
    """
    if override in ("uk", "en"):
        return override
    if query_language == "en":
        return "en"
    # uk OR any non-en cyrillic OR und → UA per FR-4 default
    return "uk"


# ── Output-language post-validator (used in validate node, Sprint 3) ────────


def detect_response_language(text: str) -> str:
    """Classify LLM output language.

    Returns one of: "uk", "en", "ru", "mixed_cyrillic", "other".

    Used by the validate node (Sprint 3) to enforce FR-4: if the LLM
    drifted into RU despite the prompt's "answer in UA only" rule, we
    trigger regenerate-with-reinforced-prompt edge.
    """
    if not text or not text.strip():
        return "other"
    cleaned = re.sub(r"\[[^\]]+\]", " ", text)
    cleaned = re.sub(r"\*[A-Z][a-z]+\s+[a-z]+\*", " ", cleaned)

    has_cyrillic = bool(_CYRILLIC.search(cleaned))
    has_ua_only = bool(_UA_ONLY.search(cleaned))
    has_ru_only = bool(_RU_ONLY.search(cleaned))

    if has_cyrillic:
        if has_ua_only and not has_ru_only:
            return "uk"
        if has_ru_only and not has_ua_only:
            return "ru"
        if has_ua_only and has_ru_only:
            return "mixed_cyrillic"
        # Cyrillic but no distinguishing letters — short text. Trust the
        # text being UA (we explicitly asked for UA in prompt).
        return "uk"

    # No cyrillic at all → English heuristic via common function words.
    en_words = re.search(
        r"\b(the|and|of|in|for|to|with|is|are|this|that|treatment|species|veterinarian)\b",
        cleaned, re.IGNORECASE,
    )
    return "en" if en_words else "other"
