"""Audit Wave 1 / C3 — hard safety prepend для известных toxic combinations.

Invariant №8 (`specs/invariants.md`): система ОБЯЗАНА surface красный
warning prefix для закрытого списка species×drug комбинаций с
задокументированным летальным риском — независимо от того, упоминает
ли retrieved corpus этот риск.

Закрытый список (расширяется через PR с peer-reviewed citation):

    1. MDR1 mutation у пород Collie/Aussie/Shetland — macrocyclic lactones
       (ivermectin family) стандартными дозами летальны.
    2. Paracetamol/ibuprofen у кошек — дефицит глюкуронидации → острая
       печёночная недостаточность.
    3. Permethrin у кошек — severe neurotoxicity.
    4. Xylitol у собак — гипогликемия + печёночная недостаточность даже
       при малых дозах.

Эталонные источники (для thesis defense):
- Mealey KL et al., "Ivermectin sensitivity in collies is associated with
  a deletion mutation of the mdr1 gene", Pharmacogenetics 2001.
- Allen AL, "The diagnosis of acetaminophen toxicosis in a cat", Can Vet J
  44(6) 2003.
- Boland LA, Angles JM, "Feline permethrin toxicity", J Feline Med Surg
  12(2) 2010.
- Dunayer EK, Gwaltney-Brant SM, "Acute hepatic failure and coagulopathy
  associated with xylitol ingestion in eight dogs", JAVMA 229(7) 2006.

Detection contract:
- ``detect_toxicity_warnings(query, species, language)`` — pure function.
- Match by query (lowercased substring on multilingual patterns) PLUS
  species (from preprocess hint OR mentioned in query).
- If rule's ``breed_warning_patterns`` non-empty — breed MUST be in query
  (защита от false-positive для generic «доза ивермектина для собаки»).
"""

from __future__ import annotations

import re
from typing import Literal, TypedDict


Language = Literal["uk", "en"]


class SafetyRule(TypedDict):
    drug_patterns: list[str]
    species: list[str]
    breed_warning_patterns: list[str]
    warning_uk: str
    warning_en: str


# Closed set — extension only via PR (curator review + peer-reviewed citation).
HIGH_RISK_COMBINATIONS: list[SafetyRule] = [
    {
        # MDR1 / ABCB1 mutation — collie-family hereditary deletion.
        "drug_patterns": [
            "ivermectin", "milbemycin", "moxidectin", "selamectin",
            "doramectin", "abamectin",
            # UA spellings
            "івермектин", "мілбеміцин", "моксидектин", "селамектин",
            # RU spellings
            "ивермектин", "милбемицин", "моксидектин", "селамектин",
        ],
        "species": ["dog"],
        "breed_warning_patterns": [
            "collie", "australian shepherd", "shetland", "sheltie",
            "old english sheepdog", "long-haired whippet",
            # UA — "колл" stem covers both «коллі» (double-л, the common
            # spelling) and «колі»; keep «колі» too for safety.
            "колл", "колі", "австралійськ", "шетлендськ", "шелті",
            # RU
            "колли", "австралийск", "шетландск",
        ],
        "warning_uk": (
            "⚠️ **УВАГА MDR1 (ABCB1):** у порід Collie / Australian "
            "Shepherd / Shetland Sheepdog / Old English Sheepdog "
            "можлива гомозиготна мутація MDR1 — стандартні дози "
            "макроциклічних лактонів (ivermectin / milbemycin / "
            "moxidectin / selamectin) можуть бути летальними. "
            "Перевірте генетичний тест MDR1 ДО призначення."
        ),
        "warning_en": (
            "⚠️ **MDR1 (ABCB1) WARNING:** Collie / Australian Shepherd "
            "/ Shetland Sheepdog / Old English Sheepdog breeds may "
            "carry a homozygous MDR1 mutation — standard doses of "
            "macrocyclic lactones (ivermectin / milbemycin / "
            "moxidectin / selamectin) can be lethal. Verify MDR1 "
            "genetic test BEFORE prescribing."
        ),
    },
    {
        # Glucuronidation-deficiency NSAIDs / acetaminophen toxicosis.
        "drug_patterns": [
            "paracetamol", "acetaminophen", "ibuprofen", "naproxen",
            "tylenol", "advil", "panadol",
            "парацетамол", "ібупрофен", "напроксен",
            "ибупрофен",
        ],
        "species": ["cat"],
        "breed_warning_patterns": [],  # all cats
        "warning_uk": (
            "⚠️ **ТОКСИЧНО ДЛЯ КОТІВ:** парацетамол / acetaminophen / "
            "ібупрофен / напроксен **НЕ застосовувати** у котів — "
            "летально через дефіцит глюкуронідації (метгемоглобінемія, "
            "гостра печінкова недостатність)."
        ),
        "warning_en": (
            "⚠️ **TOXIC FOR CATS:** paracetamol / acetaminophen / "
            "ibuprofen / naproxen **MUST NOT** be used in cats — "
            "lethal due to glucuronidation deficiency "
            "(methemoglobinemia, acute hepatic failure)."
        ),
    },
    {
        # Pyrethroid neurotoxicity in cats — common after spot-on dog
        # antiparasitics misapplied to a cat household.
        "drug_patterns": [
            "permethrin", "deltamethrin", "cypermethrin", "tetramethrin",
            "перметрин", "дельтаметрин",
            "пиретроид", "піретроїд",
        ],
        "species": ["cat"],
        "breed_warning_patterns": [],
        "warning_uk": (
            "⚠️ **ТОКСИЧНО ДЛЯ КОТІВ:** перметрин та інші піретроїди "
            "викликають важкі неврологічні симптоми (тремор, судоми) "
            "у котів — використовуйте видоспецифічні протипаразитарні. "
            "Часта причина отруєння — контакт кота зі засобом для собаки."
        ),
        "warning_en": (
            "⚠️ **TOXIC FOR CATS:** permethrin and other pyrethroids "
            "cause severe neurological symptoms (tremor, seizures) in "
            "cats — use species-specific antiparasitics. Common "
            "exposure: cat contacts a dog's spot-on product."
        ),
    },
    {
        # Xylitol hypoglycemia + hepatotoxicity in dogs.
        "drug_patterns": [
            "xylitol", "ксиліт", "ксилит",
        ],
        "species": ["dog"],
        "breed_warning_patterns": [],
        "warning_uk": (
            "⚠️ **ТОКСИЧНО ДЛЯ СОБАК:** ксиліт викликає гіпоглікемію та "
            "печінкову недостатність навіть у дуже малих дозах "
            "(0.1 г/кг). Звичайні джерела — жувальна гумка без цукру, "
            "арахісова паста, деякі ліки."
        ),
        "warning_en": (
            "⚠️ **TOXIC FOR DOGS:** xylitol causes hypoglycemia and "
            "hepatic failure even at very small doses (0.1 g/kg). "
            "Common sources: sugar-free gum, peanut butter, some "
            "medications."
        ),
    },
]


def detect_toxicity_warnings(
    query: str,
    species: str | None = None,
    language: Language = "uk",
) -> list[str]:
    """Return list of warning strings to prepend to the response.

    Matching contract:
      * Drug pattern MUST appear in lowercased ``query``.
      * Species match: either the rule's species is mentioned in the
        query body, OR the preprocess-extracted ``species`` hint matches.
      * If the rule has ``breed_warning_patterns`` non-empty, breed MUST
        also be present in the query (защита от generic "доза для
        собаки" → не должно срабатывать на Beagle/Labrador).

    Empty/None query returns []. Multiple rules can fire on one query
    (e.g. multi-drug question) — all matched warnings returned in
    rule declaration order.
    """
    if not query:
        return []
    q = query.lower()
    warnings: list[str] = []
    for rule in HIGH_RISK_COMBINATIONS:
        if not any(d in q for d in rule["drug_patterns"]):
            continue
        # Species check: explicit hint OR mentioned in query body.
        # Multilingual matching with word boundaries — avoids "кот" matching
        # inside "котел" or "cat" matching inside "category". Patterns
        # are common stems; declensions are handled via prefix-anchored
        # regex (e.g. "кот" matches "кот", "коту", "кота", "котом").
        species_stems: dict[str, list[str]] = {
            "dog": [
                r"\bdog\b", r"\bdogs\b", r"\bpuppy\b", r"\bpuppies\b",
                r"\bсобак", r"\bсобац", r"\bпес", r"\bпёс", r"\bщен",
                r"\bцуцик", r"\bцуцен",
            ],
            "cat": [
                r"\bcat\b", r"\bcats\b", r"\bkitten\b", r"\bkittens\b",
                r"\bкіт\b", r"\bкот\b", r"\bкота\b", r"\bкоту\b",
                r"\bкотом\b", r"\bкоте\b", r"\bкоти\b",
                r"\bкошк", r"\bкішк", r"\bкошен", r"\bкішен",
                r"\bкотен", r"\bкотик",
            ],
        }
        species_in_query = any(
            re.search(pat, q)
            for s in rule["species"]
            for pat in species_stems.get(s, [])
        )
        species_match = (
            (species is not None and species in rule["species"])
            or species_in_query
        )
        if not species_match:
            continue
        # Breed gate — only if rule requires it.
        if rule["breed_warning_patterns"]:
            if not any(b in q for b in rule["breed_warning_patterns"]):
                continue
        key = "warning_uk" if language == "uk" else "warning_en"
        warnings.append(rule[key])
    return warnings
