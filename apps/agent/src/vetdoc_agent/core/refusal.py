"""Sprint 3: refusal message templates + dispatch.

Closed enum of refusal reasons (mirrors `agent_queries.refusal_reason`
DB ENUM). Each reason × each output language = one canonical string.
Functions return ALREADY-LANGUAGE-LOCALIZED text so the validate node
doesn't have to know about FR-4 either.

All refusals end with the vet-disclaimer per spec.md FR-3 rule 5 —
this is the user-visible "safe phrase" the operator can read aloud.

Audit Wave 1 / C1 (spec §FR-2 «Soft warning»): ``check_confidence`` +
``low_confidence_banner`` provide a SOFT trigger — a warning banner is
prepended to an otherwise-successful response when mean retrieval
distance exceeds a configurable threshold. This is NOT a refusal —
the operator still gets the answer + citations; the banner just marks
"retrieval was on the edge of what corpus covers, double-check".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal

RefusalReason = Literal["no_data", "no_species", "clarify", "grounded"]
OutputLang = Literal["uk", "en"]


# ── Templates ────────────────────────────────────────────────────────────────
# Two-key dict keyed by (reason, language). Single source of truth — any
# wording change goes through git review (PR diff is one line).

# ── Unified "no answer in the corpus" template ──────────────────────────────
# Per product decision (admissions-demo follow-up): no_data ("0 chunks") and
# grounded ("chunks retrieved but answer not supported") look identical to the
# end user — both mean "our knowledge base doesn't cover this". They share ONE
# call-center-toned message so the assistant never reads like a system error.
# The DB `refusal_reason` ENUM still records the distinct code (no_data vs
# grounded) for audit/corpus-gap analysis; only the visible wording is shared.
_NO_ANSWER_UK = (
    "На жаль, у завантажених джерелах немає інформації для відповіді на це "
    "запитання.\n\n"
    "Що можна зробити:\n"
    "  • уточніть запит — вкажіть вид тварини, вік/вагу, препарат або "
    "захворювання;\n"
    "  • зверніться до ветеринарного лікаря клініки.\n\n"
    "Якщо ви не змогли отримати відповідь — зв'яжіться з нашою ветеринарною "
    "клінікою.\n\n"
    "Остаточний діагноз може встановити лише ветеринарний лікар. Цю відповідь слід розцінювати як рекомендацію, а не як медичне призначення."
)
_NO_ANSWER_EN = (
    "Unfortunately, the loaded sources do not contain information to answer "
    "this question.\n\n"
    "What you can do:\n"
    "  • refine your query — specify the animal species, age/weight, drug or "
    "condition;\n"
    "  • contact the clinic's veterinarian.\n\n"
    "If you could not get an answer, please contact our veterinary clinic.\n\n"
    "Only a veterinarian can establish a final diagnosis. This answer should be regarded as a recommendation, not a medical prescription."
)


_TEMPLATES: dict[tuple[str, str], str] = {
    # ── no_data: Chroma returned 0 chunks above relevance threshold ──
    # Shares the unified no-answer copy with `grounded` (see above).
    ("no_data", "uk"): _NO_ANSWER_UK,
    ("no_data", "en"): _NO_ANSWER_EN,

    # ── no_species: species named is not covered by the corpus ──
    # Body is formatted with the species name; helps the operator decide
    # whether to consult a different reference.
    ("no_species", "uk"): (
        "У базі немає даних для виду «{species}». "
        "Міжвидова екстраполяція дози заборонена (різний метаболізм). "
        "Зверніться до видоспецифічної літератури або ветеринарного лікаря.\n\n"
        "Остаточний діагноз може встановити лише ветеринарний лікар. Цю відповідь слід розцінювати як рекомендацію, а не як медичне призначення."
    ),
    ("no_species", "en"): (
        'No data available for species "{species}" in the loaded corpus. '
        "Cross-species dose extrapolation is forbidden (different metabolism). "
        "Consult species-specific literature or a veterinarian.\n\n"
        "Only a veterinarian can establish a final diagnosis. This answer should be regarded as a recommendation, not a medical prescription."
    ),

    # ── clarify: query implies dose/treatment but missing critical context ──
    ("clarify", "uk"): (
        "Уточніть, будь ласка, контекст запиту:\n"
        "  • Який вид тварини?\n"
        "  • Яка вага / вік?\n"
        "  • Який препарат або яке захворювання?\n\n"
        "Без цих даних я не можу дати безпечну рекомендацію — "
        "дози і протоколи залежать від кожного з цих параметрів."
    ),
    ("clarify", "en"): (
        "Please clarify the context of your question:\n"
        "  • Which animal species?\n"
        "  • What weight / age?\n"
        "  • Which drug or condition?\n\n"
        "Without these details I cannot provide a safe recommendation — "
        "doses and protocols depend on each of these parameters."
    ),

    # ── grounded: LLM produced text but it isn't backed by retrieved chunks
    # (detected by grounded_check.detect_llm_refusal OR by
    # validate_grounding returning ungrounded). Same user-visible copy as
    # no_data — both mean "the corpus doesn't cover this". The distinct
    # reason code lives in the DB log, not in the wording.
    ("grounded", "uk"): _NO_ANSWER_UK,
    ("grounded", "en"): _NO_ANSWER_EN,
}


def refusal_message(reason: RefusalReason, language: OutputLang, **fmt) -> str:
    """Return the canonical refusal text for (reason, language).

    `fmt` keyword args are passed to `.format()` — currently only
    `species` is consumed by the `no_species` template.

    Raises KeyError if reason/language are out of the closed set; this
    is a programming error (caller wrote a typo), not a runtime user
    issue, so we don't soft-default.
    """
    template = _TEMPLATES[(reason, language)]
    return template.format(**fmt)


# Convenience wrappers — make graph nodes read like English prose.

def refusal_no_data(language: OutputLang) -> str:
    return refusal_message("no_data", language)


def refusal_no_species(language: OutputLang, *, species: str) -> str:
    return refusal_message("no_species", language, species=species)


def refusal_clarify(language: OutputLang) -> str:
    return refusal_message("clarify", language)


def refusal_grounded(language: OutputLang) -> str:
    return refusal_message("grounded", language)


# ── Safety contraindication note ────────────────────────────────────────────
# Used when a toxicity warning (Invariant №8) fires AND the model would
# otherwise refuse for lack of a dose. The warning IS the answer — we must
# NOT contradict it with a "no information / cannot ground" refusal. This note
# explains why no dose is given and closes with the disclaimer.
_CONTRAINDICATION_NOTE: dict[str, str] = {
    "uk": (
        "Безпечну дозу не наведено: у цьому випадку застосування протипоказане. "
        "Зверніться до ветеринарного лікаря, щоб підібрати безпечну "
        "альтернативу.\n\n"
        "Остаточний діагноз може встановити лише ветеринарний лікар. Цю відповідь слід розцінювати як рекомендацію, а не як медичне призначення."
    ),
    "en": (
        "No safe dose is given: this combination is contraindicated. Contact "
        "a veterinarian to choose a safe alternative.\n\n"
        "Only a veterinarian can establish a final diagnosis. This answer should be regarded as a recommendation, not a medical prescription."
    ),
}


def contraindication_note(language: OutputLang) -> str:
    """Localized note shown after a toxicity warning when no dose is provided
    because the substance is contraindicated for the species."""
    return _CONTRAINDICATION_NOTE[language]


# ── Soft warning: low retrieval confidence ──────────────────────────────────
#
# Audit Wave 1 / C1 — closes documentation-implementation drift between
# specs/invariants.md operational constants row and missing function.
# Threshold default 0.55 chosen empirically per spec §FR-2 (e5-large
# cosine-distance scale: corpus-typical median ~0.42, p90 ~0.58 from
# Sprint 7 corpus). Banner is informational; does NOT block the answer.

_LOW_CONFIDENCE_BANNER: dict[str, str] = {
    "uk": "⚠️ Низька впевненість retrieval — перевірте джерела.",
    "en": "⚠️ Low retrieval confidence — verify sources.",
}


def check_confidence(
    chunks: Iterable[Mapping[str, Any]] | None,
    *,
    threshold: float = 0.55,
) -> bool:
    """Return True if mean(chunk.distance) > threshold across retrieved chunks.

    Distances come from Chroma's vector search (cosine-distance scale for
    the e5-large family; lower = more similar). Chunks without a distance
    (e.g. master pull-ups that didn't go through the similarity search)
    contribute nothing — they're skipped, NOT counted as 0.

    Returns False when ``chunks`` is empty or no chunk carries a
    distance — there's nothing to be uncertain about; the no_data
    refusal would have already fired in that branch.
    """
    if not chunks:
        return False
    distances: list[float] = []
    for c in chunks:
        d = c.get("distance") if isinstance(c, Mapping) else getattr(c, "distance", None)
        if d is None:
            continue
        try:
            distances.append(float(d))
        except (TypeError, ValueError):
            continue
    if not distances:
        return False
    mean_distance = sum(distances) / len(distances)
    return mean_distance > threshold


def low_confidence_banner(language: OutputLang) -> str:
    """Localized soft-warning banner — prepended to the response when
    ``check_confidence`` triggers. Spec §FR-2 «Soft warning»."""
    return _LOW_CONFIDENCE_BANNER[language]
