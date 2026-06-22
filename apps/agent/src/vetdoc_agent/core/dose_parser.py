"""Phase 4 Sprint 2 — Dose parser.

Extracts numeric per-kg dose ranges from veterinary edge ``context``
strings. Used by ``detect_conflicts.py`` to decide whether two
DOSED_FOR_SPECIES edges from different sources are actually in conflict
or just differently-worded versions of the same regimen.

Coverage: English `mg/kg`, `mcg/kg`, `µg/kg`, `g/kg`, single dose or
``low-high`` range. Decimals and surrounding context (route, frequency)
are tolerated. Cyrillic patterns + total-mg dosing are out of MINIMUM
scope per spec §FR-5 (Phase 4.5 backlog).

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-5.
Plan ref: specs/phase-4-corpus-lifecycle/plan.md §6.2.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


# ──────────────────────────────────────────────────────────────────────────────
# Regex pattern matches:
#   <num>[-<num>] <unit>/kg
# where:
#   <num>  = int or decimal (10, 0.5, 1.25)
#   <unit> = mg | mcg | µg | g (case-insensitive)
# Whitespace around the dash, around the slash, and between number and unit
# are all tolerated. Both space and no-space variants accepted.
# ──────────────────────────────────────────────────────────────────────────────
DOSE_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?)\s*"          # low number
    r"(?:-\s*(\d+(?:\.\d+)?))?"    # optional -high
    r"\s*(mg|mcg|µg|g)\s*/\s*kg",  # unit / kg
    re.IGNORECASE,
)


UNIT_TO_MG_FACTOR: dict[str, float] = {
    "mg": 1.0,
    "mcg": 0.001,
    "µg": 0.001,
    "g": 1000.0,
}


@dataclass(frozen=True)
class DoseRange:
    """Range of per-kg dosing, normalised to mg/kg."""
    min_mg_per_kg: float
    max_mg_per_kg: float


def parse_dose(text: str) -> DoseRange | None:
    """Return DoseRange in mg/kg, or None if no recognised pattern.

    Single-number doses produce a degenerate range (min == max).
    Multiple matches in one string: the FIRST is used (real-world edge
    contexts cite one regimen; multiple matches usually mean unrelated
    bookkeeping numbers — ignoring them is safer than averaging).
    """
    if not text:
        return None
    m = DOSE_PATTERN.search(text)
    if not m:
        return None
    low = float(m.group(1))
    high = float(m.group(2)) if m.group(2) else low
    unit = m.group(3).lower()
    factor = UNIT_TO_MG_FACTOR.get(unit, 1.0)
    return DoseRange(low * factor, high * factor)


def doses_overlap(a: DoseRange, b: DoseRange, tolerance_pct: float = 5.0) -> bool:
    """True if the two ranges overlap within ``tolerance_pct``.

    Used so that "10-20 mg/kg" and "10-22 mg/kg" (different sources
    rounding the same regimen) do NOT flag as conflict; whereas
    "10 mg/kg" vs "15 mg/kg" (truly different protocols) do flag.

    Tolerance applies symmetrically — each range is widened by
    ``tolerance_pct`` percent before checking overlap.
    """
    tol = tolerance_pct / 100.0
    a_min_e = a.min_mg_per_kg * (1 - tol)
    a_max_e = a.max_mg_per_kg * (1 + tol)
    b_min_e = b.min_mg_per_kg * (1 - tol)
    b_max_e = b.max_mg_per_kg * (1 + tol)
    return not (a_max_e < b_min_e or b_max_e < a_min_e)
