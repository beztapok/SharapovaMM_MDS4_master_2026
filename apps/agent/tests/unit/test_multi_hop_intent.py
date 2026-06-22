"""Phase 3 Sprint 3 — multi_hop intent detection.

Verifies the new patterns added to detect_query_intent without regressing
the existing list / factual / definitional buckets.
"""

from __future__ import annotations

import pytest

from vetdoc_agent.core.preprocess import (
    MAX_TOKENS_BY_INTENT,
    RETRIEVAL_CONFIG_BY_INTENT,
    detect_query_intent,
)


# ── multi_hop wins (highest precedence) ──────────────────────────────────────


@pytest.mark.parametrize("q", [
    # UA — contraindications
    "Які антибіотики протипоказані кошкам з нирковою недостатністю?",
    "Чи можна давати амоксицилін при печінковій недостатності кошкам?",
    "Сумісність метронідазолу з ивермектином у собак",
    # RU
    "Какие антибиотики противопоказаны кошкам с печёночной недостаточностью?",
    "Можно давать амоксициллин при заболеваниях печени с собакой?",
    "Совместим ли празиквантел с ивермектином у кошек",
    "Безопасно для собаки с почечной недостаточностью?",
    # EN
    "Are amoxicillin and metronidazole safe for cats with liver disease?",
    "Drugs contraindicated in cats having renal disease",
    "Can I give ivermectin to a collie with heartworm?",
    "Drugs that interact with warfarin",
    "Is amoxicillin compatible with metronidazole?",
])
def test_multi_hop_phrases_detected(q):
    assert detect_query_intent(q) == "multi_hop", f"failed for: {q!r}"


# ── factual / list / definitional should NOT be misclassified as multi_hop ───


@pytest.mark.parametrize("q,expected", [
    # factual (single-entity, dose-style) — must NOT become multi_hop
    ("Доза амоксициллина для кошки 4 кг?", "factual"),
    ("Dose of amoxicillin for a 4kg cat", "factual"),
    # list (broad enumeration) — must stay list
    ("Які препарати застосовуються для профілактики гельмінтозів?", "list"),
    ("Recommendations for cat parasite prevention", "list"),
    # definitional — must stay definitional
    ("Що таке дирофіляріоз?", "definitional"),
    ("What is leptospirosis?", "definitional"),
    # empty / whitespace — factual default
    ("", "factual"),
    ("   ", "factual"),
])
def test_non_multi_hop_intents_preserved(q, expected):
    assert detect_query_intent(q) == expected, f"{q!r} expected {expected}"


# ── precedence: multi_hop wins over list when both patterns match ────────────


def test_multi_hop_wins_over_list_when_both_match():
    # "Які препарати протипоказані..." matches list ("які препарати")
    # and multi_hop ("протипоказан"). multi_hop should win.
    q = "Які препарати протипоказані кошкам з печінковою недостатністю?"
    assert detect_query_intent(q) == "multi_hop"


# ── RETRIEVAL_CONFIG_BY_INTENT["multi_hop"] exists with sensible defaults ────


def test_multi_hop_retrieval_config_present():
    cfg = RETRIEVAL_CONFIG_BY_INTENT["multi_hop"]
    assert cfg["k"] >= 10
    assert cfg["fetch_k"] >= 25
    assert 0.0 <= cfg["lambda_mult"] <= 1.0


def test_multi_hop_max_tokens_present():
    assert MAX_TOKENS_BY_INTENT["multi_hop"] >= 1024
