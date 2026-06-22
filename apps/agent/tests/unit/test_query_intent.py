"""Sprint 7 Fix B: query-intent detector tests.

Verifies the routing keys that decide whether the retriever uses the
default MMR config (k=10, λ=0.5) or the depth-tuned config (k=20, λ=0.7,
fetch_k=50) — see core/preprocess.py::detect_query_intent.

Centerpiece: the §11.8 cat-prevention query, which produced 20-40%
Completeness on baseline + Fix A but is expected to climb with Fix B
because k=20 + lower λ pulls multiple chunks from the same key page.
"""

from __future__ import annotations

import pytest

from vetdoc_agent.core.preprocess import (
    RETRIEVAL_CONFIG_BY_INTENT,
    detect_query_intent,
)


# ── List-style queries ──────────────────────────────────────────────────────

@pytest.mark.parametrize("query", [
    # The §11.8 centerpiece — must NOT be misclassified.
    "Які заходи профілактики паразитів у дорослих котів?",
    "Які рекомендації надати для власника кота для профілактики паразитів?",
    "Які заходи профілактики гельмінтів у дорослих собак?",
    # RU equivalents
    "Какие рекомендации для профилактики глистов у собак?",
    "Какие меры профилактики паразитов у кошек?",
    "Как часто проводить дегельминтизацию?",
    # EN equivalents
    "What recommendations for cat parasite prevention?",
    "What drugs are used for deworming dogs?",
    "List of anthelmintic drugs.",
    "How often to treat puppies?",
    # Sprint 7 round 5 — zoonosis / mechanism / enumeration queries
    # (user reported these landed as factual and missed half the corpus)
    "які і як паразити можуть передатися від собаки до людини",
    "Які паразити загрожують котам?",
    "Які гельмінти небезпечні для людини?",
    "Як передаються паразити від собак?",
    "Якими шляхами заражаються діти від тварин?",
    "какие паразиты собак опасны для человека?",
    "как передаются гельминты от животных к человеку",
    "Which parasites can be transmitted from dogs to humans?",
    "How are parasites transmitted to children?",
])
def test_list_style_queries_classified_as_list(query):
    assert detect_query_intent(query) == "list"


# ── Definitional queries ────────────────────────────────────────────────────

@pytest.mark.parametrize("query", [
    "Що таке Toxocara canis?",
    "Что такое Echinococcus?",
    "What is Dirofilaria immitis?",
])
def test_definitional_queries_classified_as_definitional(query):
    assert detect_query_intent(query) == "definitional"


# ── Factual fallback ────────────────────────────────────────────────────────

@pytest.mark.parametrize("query", [
    "Доза празиквантела для собаки 15 кг при тениозе",
    "Где распространён Echinococcus multilocularis в Европе?",
    "У собаки кров'янистий пронос",
])
def test_specific_factual_queries_use_default_config(query):
    assert detect_query_intent(query) == "factual"


# ── Empty / whitespace ─────────────────────────────────────────────────────

def test_empty_query_defaults_to_factual():
    assert detect_query_intent("") == "factual"
    assert detect_query_intent("   ") == "factual"


# ── Config table contract ──────────────────────────────────────────────────

def test_retrieval_config_table_covers_all_intents():
    """Every intent literal must have a config entry — silent default
    would mask routing bugs."""
    for intent in ("list", "factual", "definitional"):
        assert intent in RETRIEVAL_CONFIG_BY_INTENT
        cfg = RETRIEVAL_CONFIG_BY_INTENT[intent]
        assert {"k", "fetch_k", "lambda_mult"} <= set(cfg.keys())


def test_list_intent_actually_widens_retrieval():
    """list config MUST request more chunks AND lower diversity than
    factual — otherwise Fix B is a no-op."""
    factual = RETRIEVAL_CONFIG_BY_INTENT["factual"]
    listc = RETRIEVAL_CONFIG_BY_INTENT["list"]
    assert listc["k"] > factual["k"]
    assert listc["fetch_k"] > factual["fetch_k"]
    assert listc["lambda_mult"] > factual["lambda_mult"]
