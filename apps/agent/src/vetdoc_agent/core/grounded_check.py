"""Grounded-refusal detector — recognizes when the LLM itself decided to
refuse because chunks didn't contain the answer.

Sprint 2 endpoint passed the LLM response straight through unchanged.
Sprint 3 wraps it: if the model emitted the canonical "Інформація
відсутня" phrase (or its EN equivalent), we surface that as
`refused=True, reason=grounded` in the API response — the frontend
needs this to show a refusal banner instead of a normal answer bubble.

Also handles the auxiliary case where the model produced an answer that
NO citation could be grounded against (ungrounded text → likely
hallucination) — that's enforced by `validate_grounding` upstream,
this module just provides the regex side.
"""

from __future__ import annotations

import re

# Patterns that mean "the model refused based on what was in the chunks".
# Conservative — only match the EXACT canonical phrasings we asked for in
# the prompt (rule 1: "say: Інформація відсутня у завантажених джерелах").
# A loose match (any "не знаю") would over-trigger on UC1-style answers
# with a hedged closing sentence.
_LLM_REFUSAL_PATTERNS = [
    # UA — canonical
    re.compile(r"інформац[іі]я\s+відсутн[яі]\s+у\s+завантажен", re.IGNORECASE),
    # UA — alt wording the model might emit
    re.compile(r"немає\s+(даних|інформації)\s+(у\s+)?(базі|фрагментах|джерелах)", re.IGNORECASE),
    # EN — canonical
    re.compile(r"information\s+not\s+available\s+in\s+the\s+loaded\s+sources", re.IGNORECASE),
    # EN — alt wording
    re.compile(r"no\s+(data|information)\s+(available|found)\s+(in\s+)?(the\s+)?(corpus|sources|fragments|knowledge\s*base)",
               re.IGNORECASE),
    # Cross-species refusal phrasing
    re.compile(r"у\s+базі\s+немає\s+даних\s+для\s+виду", re.IGNORECASE),
    re.compile(r"no\s+data\s+available\s+for\s+species", re.IGNORECASE),
]

# Subset of the above that specifically means "the asked-about species is not
# covered" (vs. a generic no-data refusal). Used to route the refusal to the
# `no_species` reason code + message, which explains the cross-species ban —
# rather than the generic "no answer / clarify the species" copy, which is
# confusing when the user DID name the species (e.g. "dose for a parrot").
_SPECIES_REFUSAL_PATTERNS = [
    re.compile(r"немає\s+даних\s+для\s+виду", re.IGNORECASE),
    re.compile(r"no\s+data\s+available\s+for\s+species", re.IGNORECASE),
]


def detect_llm_refusal(response_text: str) -> bool:
    """True if the LLM's free-text output contains an in-template refusal.

    Looks ONLY at the body of the response. Citations and disclaimer text
    are stripped first so we don't trigger on a citation that happens to
    mention 'информация'.
    """
    if not response_text or not response_text.strip():
        return False
    # Strip citation brackets so their content doesn't leak into the regex.
    cleaned = re.sub(r"\[[^\]]+\]", " ", response_text)
    return any(pat.search(cleaned) for pat in _LLM_REFUSAL_PATTERNS)


def detect_llm_species_refusal(response_text: str) -> bool:
    """True if the refusal is specifically a "species not covered" refusal.

    Narrower than `detect_llm_refusal`: only the cross-species phrasings the
    prompt (rule #2) instructs the model to emit when the asked-about species
    is absent from the fragments. Lets the caller route to reason=no_species.
    """
    if not response_text or not response_text.strip():
        return False
    cleaned = re.sub(r"\[[^\]]+\]", " ", response_text)
    return any(pat.search(cleaned) for pat in _SPECIES_REFUSAL_PATTERNS)


def is_grounded_refusal(grounding: dict, *, llm_refused: bool) -> bool:
    """Decide whether a generated answer must be replaced with the canonical
    grounded refusal.

    Experiment fix (grounding-false-refusal). Policy: refuse ONLY on a
    TOTAL grounding failure —

      * the model itself emitted an in-template refusal (`llm_refused`), OR
      * it produced citations of which NOT ONE grounds (pure hallucination).

    A PARTIAL failure — some citations ground, some don't — keeps the answer.
    The previous streaming rule ("≥50% ungrounded → refuse") voided otherwise
    good multi-fact answers whenever the model appended a stray citation to a
    document outside the current retrieval, which produced nondeterministic
    refusals on byte-identical input. INV-3 still holds: a response whose
    citations are ALL ungrounded is refused.

    Note: a long answer carrying ZERO citations is NOT refused here (citation
    format lapse ≠ ungrounded content) — that mirrors the Sprint 7 decision
    to surface the model's content rather than overriding it.
    """
    if llm_refused:
        return True
    total = grounding.get("citation_count", 0)
    grounded = grounding.get("grounded_count", 0)
    return total > 0 and grounded == 0
