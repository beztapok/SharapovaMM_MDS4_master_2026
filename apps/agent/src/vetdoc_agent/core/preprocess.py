"""Sprint 3 preprocess — full-taxonomy hint extraction + missing-context check.

Replaces the Sprint-1 placeholder `naive_extract_species` (a hand-rolled
8-token regex) with a real lookup through Phase 1's
`vetdoc.domain.taxonomy.SPECIES_ALIASES` covering UA/RU/EN/Latin labels.

Two functions:
  * `extract_filter_hints(query)` → {species, drug_terms} via taxonomy
    lookup over individual tokens AND multi-word phrases.
  * `check_for_missing_context(query, hints)` → bool — true means the
    query implies a dose/treatment question but doesn't name the
    target species or drug, so the agent should clarify instead of
    guessing (FR-2 trigger 3, UC2).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

# Phase 1 is the source of truth for taxonomy — multilingual aliases
# (UA / RU / EN) cover the common cases. Drugs list is treated as a
# closed enum of CATEGORIES, not individual drug names; for now we
# detect drug NAMES by looking for known ones in the query.
from vetdoc.domain.taxonomy import SPECIES_ALIASES, normalize_species

logger = logging.getLogger(__name__)


# ── Supplemental morphological stems ────────────────────────────────────────
# Phase 1 taxonomy lists DISCRETE inflected forms (e.g. "собака", "собаки").
# Cyrillic morphology produces many more (собаке, собаку, собаках, ...) and
# listing every form pollutes the taxonomy enum. We treat short stems as
# prefix matches per canonical species — captures inflected forms without
# listing them individually.
#
# Each entry: (stem, canonical). Stem must be unique per species to avoid
# cross-collision (e.g. "кот" matches "кота"/"коту"/"котов" but not
# "котелок" because we use `\b<stem>[\w]*` boundary on the LEFT).
_CYRILLIC_STEMS: list[tuple[str, str]] = [
    # cat — UA / RU
    ("кіт", "cat"), ("кот", "cat"), ("кош", "cat"), ("кіш", "cat"),
    # dog — UA / RU. "собац" covers the UA dative/locative «собаці»
    # (к→ц palatalization) which "собак" misses.
    ("собак", "dog"), ("собац", "dog"), ("пес", "dog"), ("щен", "dog"),
    ("цуцен", "dog"),
    # rabbit
    ("крол", "rabbit"),
    # horse
    ("конь", "horse"), ("коня", "horse"), ("кін", "horse"), ("лошад", "horse"),
    # cattle
    ("коров", "cattle"), ("бык", "cattle"), ("бик", "cattle"), ("теля", "cattle"),
    ("телён", "cattle"), ("телен", "cattle"),
    # sheep
    ("овца", "sheep"), ("вівц", "sheep"), ("вівца", "sheep"),
    ("ягнят", "sheep"), ("ягня", "sheep"), ("ягн", "sheep"),
    # goat
    ("коза", "goat"), ("кози", "goat"), ("козеня", "goat"),
    # pig
    ("свин", "pig"), ("порос", "pig"),
    # hamster
    ("хомяч", "hamster"), ("хом'як", "hamster"), ("хомяк", "hamster"),
    # ferret
    ("тхір", "ferret"), ("фретк", "ferret"),
    # parrot / bird
    ("папуг", "parrot"), ("птах", "bird"), ("птиц", "bird"),
    # guinea pig (multi-word handled via SPECIES_ALIASES; no stem needed)
]


# Common drug names operators ask about. NOT exhaustive — Sprint 7 may
# expand this list based on golden Q&A patterns. Keys are surface forms
# (lowercase), values are canonical names.
_DRUG_NAME_HINTS: dict[str, str] = {
    # Antiparasitics — covered by ESCCAP corpus
    "амоксициллин": "amoxicillin", "амоксицилін": "amoxicillin",
    "amoxicillin": "amoxicillin",
    "празиквантел": "praziquantel", "praziquantel": "praziquantel",
    "эпсипрантел": "epsiprantel", "епсипрантел": "epsiprantel",
    "epsiprantel": "epsiprantel",
    "метронидазол": "metronidazole", "метронідазол": "metronidazole",
    "metronidazole": "metronidazole",
    "ивермектин": "ivermectin", "івермектин": "ivermectin",
    "ivermectin": "ivermectin",
    "мильбемицин": "milbemycin", "мільбеміцин": "milbemycin",
    "milbemycin": "milbemycin",
    "фенбендазол": "fenbendazole", "fenbendazole": "fenbendazole",
    "пирантел": "pyrantel", "пірантел": "pyrantel", "pyrantel": "pyrantel",
}

# Condition surface-form → canonical English, mirroring _DRUG_NAME_HINTS.
# Graph Condition nodes carry only English `name_en`, so a Cyrillic query
# term ("токсокароз") can never CONTAINS-match "toxocariasis" graph-side —
# without this layer GraphRAG resolves zero conditions for UA/RU queries.
# Keys are lowercase stems; matched with a left word-boundary only (`\b<stem>`)
# so morphological endings inflect freely ("токсокароз" hits "токсокарозі").
# Values MUST equal an existing Condition.name_en exactly.
_CONDITION_NAME_HINTS: dict[str, str] = {
    # Toxocariasis (roundworm)
    "токсокароз": "toxocariasis", "токсокара": "toxocariasis",
    "toxocariasis": "toxocariasis", "toxocara": "toxocariasis",
    # Dirofilariasis (heartworm)
    "дирофіляріоз": "dirofilariasis", "дирофиляриоз": "dirofilariasis",
    "дирофілярі": "dirofilariasis", "дирофилярия": "dirofilariasis",
    "dirofilariasis": "dirofilariasis", "heartworm": "dirofilariasis",
    # Echinococcosis
    "ехінококоз": "echinococcosis", "эхинококкоз": "echinococcosis",
    "ехінокок": "echinococcosis", "эхинококк": "echinococcosis",
    "echinococcosis": "echinococcosis",
    # Ancylostomiasis (hookworm)
    "анкілостомоз": "ancylostomiasis", "анкилостомоз": "ancylostomiasis",
    "анкілостом": "ancylostomiasis", "ancylostomiasis": "ancylostomiasis",
    # Trichuriasis (whipworm)
    "трихуроз": "trichuriasis", "трихоцефальоз": "trichuriasis",
    "trichuriasis": "trichuriasis",
    # Cestodiasis (tapeworms — umbrella)
    "цестодоз": "cestodiasis", "cestodiasis": "cestodiasis",
    # Taeniasis
    "теніоз": "taeniasis", "тениоз": "taeniasis", "taeniasis": "taeniasis",
    # Dipylidiasis (flea tapeworm)
    "дипілідіоз": "dipylidiasis", "дипилидиоз": "dipylidiasis",
    "dipylidiasis": "dipylidiasis",
    # Angiostrongylosis (lungworm)
    "ангіостронгільоз": "angiostrongylosis", "ангиостронгилез": "angiostrongylosis",
    "angiostrongylosis": "angiostrongylosis",
    # Helminth infections (general)
    "гельмінтоз": "helminth infections", "гельминтоз": "helminth infections",
    "helminth": "helminth infections",
}

# Verbs / nouns that imply the operator is asking about dose / treatment.
# Multi-language. If any of these appears AND no species/drug is named,
# we trigger refusal_clarify (UC2).
_DOSE_TREATMENT_MARKERS = [
    # UA / RU dose-related
    "доза", "дозу", "дозы", "дозування", "дозировк",
    "скільки давати", "сколько давать",
    "як часто", "как часто",
    # Treatment phrases
    "лікувати", "лечить", "лечение", "лікування",
    # EN
    "dose", "dosage", "treat", "treatment",
    "how much", "how often",
]


@dataclass
class FilterHints:
    """Structured output of preprocess — fed into retrieval filter."""

    species: str | None = None
    drug_terms: list[str] = field(default_factory=list)
    condition_terms: list[str] = field(default_factory=list)

    def as_log(self) -> dict:
        """JSON-friendly representation for agent_queries.filter_hints."""
        return {
            "species": self.species,
            "drug_terms": list(self.drug_terms),
            "condition_terms": list(self.condition_terms),
        }


def extract_filter_hints(query: str) -> FilterHints:
    """Extract species + drug hints from a raw query (any language).

    Match strategy:
      1. Token scan with word boundary — guards against `cat` inside
         `category` etc.
      2. Multi-word aliases (e.g. "guinea pig") are checked as substrings
         (rare case, but taxonomy contains them).

    Returns the FIRST species found (queries about TWO species are rare
    and would currently confuse the retriever; UC4 explicitly calls for
    refusal-or-clarify on cross-species).
    """
    if not query or not query.strip():
        return FilterHints()
    q_lower = query.lower()

    # ── species ─────────────────────────────────────────────────────────
    species: str | None = None
    # 1) multi-word aliases first (longer matches win)
    multi_word = [a for a in SPECIES_ALIASES if " " in a]
    for alias in sorted(multi_word, key=len, reverse=True):
        if alias in q_lower:
            species = SPECIES_ALIASES[alias]
            break

    # 2) single-token aliases via word-boundary regex
    if species is None:
        for alias, canonical in SPECIES_ALIASES.items():
            if " " in alias:
                continue
            # `\b<alias>` requires word boundary on the left; on the right
            # we allow inflected continuation (UA / RU morphology — "коти"
            # ending after "кіт"). For pure-EN tokens with risk of
            # collision (`cat` inside `category`), we require strict
            # `(?!\w)` after.
            if any(c.isalpha() and ord(c) > 127 for c in alias):
                # Cyrillic — allow morphological continuation
                pattern = r"\b" + re.escape(alias) + r"[\w]*"
            else:
                # Latin — strict word boundary on both sides
                pattern = r"\b" + re.escape(alias) + r"(?!\w)"
            if re.search(pattern, q_lower):
                species = canonical
                break

    # 3) supplemental morphological stems for Cyrillic inflections that
    # taxonomy doesn't enumerate (щенку, собаке, котятам, ...)
    if species is None:
        for stem, canonical in _CYRILLIC_STEMS:
            if re.search(r"\b" + re.escape(stem) + r"[\w]*", q_lower):
                species = canonical
                break

    # ── drugs ───────────────────────────────────────────────────────────
    drug_terms: list[str] = []
    seen: set[str] = set()
    for surface, canonical in _DRUG_NAME_HINTS.items():
        if re.search(r"\b" + re.escape(surface), q_lower):
            if canonical not in seen:
                drug_terms.append(canonical)
                seen.add(canonical)

    # ── conditions ──────────────────────────────────────────────────────
    # Same surface-form scan as drugs — gives GraphRAG a resolvable
    # Condition anchor for Cyrillic disease terms (see _CONDITION_NAME_HINTS).
    condition_terms: list[str] = []
    seen_cond: set[str] = set()
    for surface, canonical in _CONDITION_NAME_HINTS.items():
        if re.search(r"\b" + re.escape(surface), q_lower):
            if canonical not in seen_cond:
                condition_terms.append(canonical)
                seen_cond.add(canonical)

    return FilterHints(
        species=species, drug_terms=drug_terms, condition_terms=condition_terms
    )


def check_for_missing_context(query: str, hints: FilterHints) -> bool:
    """True if the query needs clarification (UC2 trigger).

    Heuristic: the query mentions dose/treatment language but doesn't
    name a species AND doesn't name a drug. Either alone is enough
    context (e.g. "Какая доза амоксициллина?" → has drug, ask "for which
    species" — but that's RAG-friendly, the corpus may have species-
    specific dosing tables. "Чем лечить кота?" → has species, retrieve
    treatment chunks).
    """
    if not query or not query.strip():
        return False
    q_lower = query.lower()
    has_dose_marker = any(m in q_lower for m in _DOSE_TREATMENT_MARKERS)
    if not has_dose_marker:
        return False
    return hints.species is None and not hints.drug_terms


# ── Sprint 7 Fix B: query-intent detector ───────────────────────────────────
# Per spec.md NFR-3 + plan.md §11.8: MMR lambda=0.5 + k=10 forces diversity
# across pages, which is GREAT for "broad fact" queries ("Echinococcus in
# Europe?") but BAD for "give me the whole list" queries — the same page
# may have 5 distinct recommendations and MMR will return 1 + 4 from other
# pages. Detect list-style intent and let the retriever switch to a
# depth-favoured config (k=20, lambda=0.7, fetch_k=50).
#
# We treat this as a closed Literal — three intents only. `factual` is the
# default for narrow specific questions; `definitional` for "what is X"
# (low recall, high precision needed).

# Patterns per intent. List patterns are REGEX (re.IGNORECASE applied
# at lookup time) so we can match flexibly across word order and inflection.
#
# Ordering matters — list is checked FIRST so that "які рекомендації від
# паразитів у кота?" lands as `list` (because of "рекомендації"), not as
# `factual`. UA/RU/EN coverage.
#
# Sprint 7 round 5 (§11.28): switched from substring to regex because
# the user's zoonosis query "які і як паразити можуть передатися від
# собаки до людини" has the question-word "які" disjoint from the noun
# "паразити" (separated by "і як") — substring "які паразит" couldn't
# match. Regex `які\s+(?:\S+\s+){0,4}паразит` handles flexible adjacency.
_LIST_INTENT_PATTERNS = (
    # UA — explicit list keywords
    r"рекомендац", r"профілактик", r"\bсписок\b", r"перелі[чк]",
    r"\bпоради\b", r"\bкроки\b",
    # UA — question-word + noun (flexible 0-5 token gap)
    r"\bяк[іи]\b(?:\s+\S+){0,5}\s*(?:заходи|препарат|антгельмінт|"
    r"паразит|гельмінт|захворюван|симптом|групи|види|можуть|бувают|бувают)",
    # UA — mechanism / transmission / infection (any inflection)
    r"передає|передат|передаю[тч]|передаєтьс|переда[ню]н",
    r"заражає|зараза|заражают|зараження|зараз[ии][тл]",
    r"\bяк часто\b", r"\bяк лікувати\b", r"\bяк запобі\b",
    r"\bяк можна\b", r"\bяким чином\b", r"\bякими шляхами\b",
    r"\bяк потрапляє\b",
    r"\bщо використову\b", r"\bщо робити\b", r"\bзапобігання\b",
    # RU
    r"рекомендац", r"профилактик", r"перечисл", r"перечен", r"совет",
    r"\bкакие\b(?:\s+\S+){0,5}\s*(?:меры|препарат|лекарств|"
    r"паразит|гельминт|заболеван|симптом|виды|могут|болезн|глист)",
    r"передаёт|передают|передаются|передача|передаётс",
    r"заражают|заражение|заражают",
    r"\bкак часто\b", r"\bкак лечить\b", r"\bкак предотвратить\b",
    r"\bкаким образом\b", r"\bкакими путями\b",
    r"\bчто использов\b", r"\bчто делать\b",
    # EN
    r"recommendation", r"prevention", r"preventive", r"\blist of\b",
    r"guideline", r"advice|advis",
    r"\bwhat\b(?:\s+\S+){0,5}\s*(?:measures|drugs|treatments|"
    r"parasites|worms|diseases|to use)",
    r"\bwhich\b(?:\s+\S+){0,5}\s*(?:parasites|worms|diseases|drugs)",
    r"\bhow\b\s+(?:are|is|do|can|to)\s+\S+\s+(?:transmitted|infect|spread)",
    r"\bhow often\b", r"\bsteps to\b", r"\bways of transmission\b",
    r"\bmodes of transmission\b",
)
# Pre-compile for perf.
_LIST_INTENT_REGEX = re.compile(
    "|".join(_LIST_INTENT_PATTERNS), re.IGNORECASE,
)

# `definitional` rare — keep narrow.
_DEFINITIONAL_INTENT_MARKERS = (
    "що таке", "что такое", "what is ", "what are ",
)


# Phase 3 Sprint 3 — multi_hop intent. Triggers GraphRAG retrieval because
# the query implies traversing relationships (drug ↔ condition ↔ species)
# rather than a single semantic match. Phrases that combine an entity with
# a constraint about ANOTHER entity → multi-hop.
_MULTI_HOP_INTENT_PATTERNS: tuple[str, ...] = (
    # UA — contraindications / compatibility / safety across two entities
    r"\bпротипоказан", r"\bне можна давати\b", r"\bне можна приймати\b",
    r"\bможна давати\b.+\b(при|з|кош|собак|кін|кролик|свин)",
    r"\bсумісн", r"\bвзаємоді\b",
    r"\bбезпечно\b.+\b(для|при)\b",
    # RU
    r"\bпротивопоказан", r"\bнельзя давать\b", r"\bнельзя принимать\b",
    r"\bможно давать\b.+\b(при|с|кош|собак|кон|кролик|свин)",
    r"\bсовместим", r"\bвзаимодейств",
    r"\bбезопасно\b.+\b(для|при)\b",
    # EN — "X for Y with Z" / "X contraindicated in Y"
    r"\bcontraindicat", r"\bsafe(?:ly)?\s+(?:for|in)\b.+\b(?:with|having)",
    r"\b(?:can|may|should)\s+(?:I|you|we)\s+(?:give|use|administer)\b.+\b(?:to|in|for)\b.+\b(?:with|having)",
    r"\binteract(?:s|ion)?\b\s+with\b",
    r"\bcompatible\b\s+with\b",
)
_MULTI_HOP_INTENT_REGEX = re.compile(
    "|".join(_MULTI_HOP_INTENT_PATTERNS), re.IGNORECASE,
)


QueryIntent = str  # "list" | "factual" | "definitional" | "multi_hop"


def detect_query_intent(query: str) -> QueryIntent:
    """Classify the user's intent for retrieval-mode routing.

    Returns "multi_hop" for queries that traverse relationships across
    entity types — contraindications, drug interactions, "can I give X
    to Y with Z" style. Phase 3 Sprint 3+ routes these through GraphRAG.

    Returns "list" for broad enumeration queries (recommendations,
    prevention, "what drugs", "how often", "list of", zoonosis "how
    transmitted" queries). These need DEPTH on the most relevant pages,
    so the retriever will switch to k=20, lambda_mult=0.7, fetch_k=100,
    page coalescing, max_tokens=3072.

    Returns "definitional" for "what is X?" style queries — answer
    typically lives in one or two chunks; default retrieval is fine.

    Returns "factual" otherwise — the existing MMR config (k=10,
    lambda=0.5, fetch_k=25) is optimal.

    Precedence: multi_hop > list > definitional > factual. multi_hop wins
    because contraindication queries also match "could be given as a
    treatment" style list patterns; we want graph traversal to take over.
    """
    if not query or not query.strip():
        return "factual"
    if _MULTI_HOP_INTENT_REGEX.search(query):
        return "multi_hop"
    # `list` wins over `definitional` ("які рекомендації…" is list-style
    # even if it contains "що" via "що використовувати").
    if _LIST_INTENT_REGEX.search(query):
        return "list"
    q_lower = query.lower()
    if any(marker in q_lower for marker in _DEFINITIONAL_INTENT_MARKERS):
        return "definitional"
    return "factual"


# Retrieval config overrides per intent. Spec.md FR-1 defaults remain
# k=10/fetch_k=25/lambda=0.5; `list` shifts toward depth + activates two-pass.
RETRIEVAL_CONFIG_BY_INTENT: dict[str, dict[str, float | int]] = {
    "factual": {"k": 10, "fetch_k": 25, "lambda_mult": 0.5, "two_pass_top_k": 0},
    "definitional": {"k": 10, "fetch_k": 25, "lambda_mult": 0.5, "two_pass_top_k": 0},
    # Fix C v3: combine wide candidate pool + page coalescing. For any
    # page where MMR/two-pass already picked ≥1 chunk (Sprint 7 round 5:
    # lowered from 2 to 1 after user's zoonosis query missed p.19/20
    # Dirofilaria — those pages had 1 selected chunk each, didn't trigger
    # coalescing at threshold=2). With threshold=1 we coalesce every
    # touched page; up to ~15-20 pages × ~7-15 chunks/page = 100-200
    # final chunks. Trade-off: larger prompt (more LLM input tokens),
    # but covers the actual failure mode where single-hit pages have
    # the most important bullets just below the MMR cut-off.
    "list": {
        "k": 20, "fetch_k": 100, "lambda_mult": 0.7,
        "two_pass_top_k": 15,
        "coalesce_pages_min_hits": 1,
    },
    # Phase 3 Sprint 3: multi_hop reuses list-style breadth for the vector
    # arm of hybrid retrieval — the graph arm provides the structural
    # reasoning, vector arm provides supporting context. Sprint 4 may tune.
    "multi_hop": {
        "k": 15, "fetch_k": 50, "lambda_mult": 0.6,
        "two_pass_top_k": 0,
    },
}


# Output token budget per intent — list queries need 2-3× headroom for
# exhaustive enumeration. Without this, Haiku 4.5 hits maxTokens=1024 and
# truncates mid-paragraph (observed on the §11.8 cat-prevention query
# when retrieval was already wide). Sprint 7 round 4 (§11.27): bumped
# list to 3072 — with table chunks (Risk Group A/B + ADDITIONAL TREATMENTS
# 5-row table + Tapeworms 3 rows + Heartworm 2 rows) the per-row
# enumeration easily reaches 2500+ output tokens for cat-prevention.
MAX_TOKENS_BY_INTENT: dict[str, int] = {
    "factual": 1024,
    "definitional": 1024,
    "list": 3072,
    # multi_hop answers tend to be comparative (drug A safe / drug B not)
    # — needs more headroom than factual but less than list-style.
    "multi_hop": 2048,
}
