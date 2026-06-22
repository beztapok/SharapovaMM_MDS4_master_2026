"""Sprint 1: species filter (Python post-filter) + naive species extractor.

These functions are pure — no DB / Chroma / model load. Fast unit coverage
for the part of retrieval that has zero infra deps.
"""

from __future__ import annotations

from vetdoc_agent.core.retriever import (
    build_where_filter,
    foreign_species_in_text,
    naive_extract_species,
    species_matches_csv,
)


# ──────────────── foreign_species_in_text (leak guard) ───────────────────────


def test_foreign_species_detects_other_species_in_parrot_answer():
    """The legal-safety case: parrot asked, answer leaks cat/dog/rabbit doses."""
    answer = (
        "Інформація відсутня для папуги.\n"
        "- Кіт: 12,5–25 мг/кг\n- Собака: 12,5–25 мг/кг\n- Кролик: 12,5–15 мг/кг"
    )
    assert foreign_species_in_text(answer, "parrot") == {"cat", "dog", "rabbit"}


def test_foreign_species_ignores_the_asked_species():
    """A dog answer that talks about dogs is NOT a leak."""
    answer = "Доза для собаки: 12,5 мг/кг. Щенятам — обережно."
    assert foreign_species_in_text(answer, "dog") == set()


def test_foreign_species_empty_when_no_species_asked():
    answer = "Кіт і собака потребують профілактики."
    assert foreign_species_in_text(answer, None) == set()


def test_foreign_species_no_false_positive_on_kotryi():
    """UA «котрий» (=which) must NOT be detected as 'cat' — the reason we use
    explicit word forms instead of the bare «кот» stem."""
    answer = "Розгляньте випадок, котрий стосується папуги та її стану."
    assert foreign_species_in_text(answer, "parrot") == set()


def test_foreign_species_no_false_positive_on_kinec():
    """UA «кінець» (=end) / «кінцівка» (=limb) must NOT be detected as 'horse'."""
    answer = "Наприкінці курсу огляньте кінцівки папуги."
    assert foreign_species_in_text(answer, "parrot") == set()


def test_foreign_species_ignores_species_named_inside_citations():
    """A multi-species SOURCE named in a citation is not a cross-species leak.
    The puppy-vaccination regression: the only 'cat' was inside
    `[..., shelter dogs and cats, p.22]`, not in the medical content."""
    answer = (
        "Вакцинація цуценят починається у 6–8 тижнів.\n"
        "[WSAVA-Vaccination-guidelines-2024, Core vaccines for shelter dogs and cats, p.22]"
    )
    assert foreign_species_in_text(answer, "dog") == set()


# ──────────────── build_where_filter ────────────────────────────────────────


def test_filter_always_includes_validation_status_approved():
    """Invariant №3: ChromaDB must NEVER return non-approved chunks.

    Phase 4 Sprint 3 added is_deprecated filtering; the validation_status
    clause stays unchanged. The where now uses ``$and`` to combine
    clauses (Chroma's required form for multi-condition where). See
    test_retriever_deprecated_filter.py for is_deprecated coverage.
    """
    f = build_where_filter()
    # Flatten $and to assert on logical content.
    clauses = f["$and"] if "$and" in f else [f]
    flat: dict = {}
    for c in clauses:
        flat.update(c)
    assert flat["validation_status"] == {"$eq": "approved"}


def test_filter_with_species_does_not_alter_clause():
    """Species filter is applied Python-side post-Chroma (see
    build_where_filter docstring). The `where` clause stays the same
    regardless of species hint; species filtering happens in `retrieve`
    via species_matches_csv on each candidate's metadata."""
    assert build_where_filter(species="cat") == build_where_filter()
    assert build_where_filter(species=None) == build_where_filter()
    assert build_where_filter(species="") == build_where_filter()


# ──────────────── species_matches_csv ───────────────────────────────────────


def test_csv_match_exact_single():
    assert species_matches_csv("dog", "dog") is True
    assert species_matches_csv("cat", "dog") is False


def test_csv_match_multivalue():
    assert species_matches_csv("cat,dog,sheep", "dog") is True
    assert species_matches_csv("cat,dog,sheep", "cat") is True
    assert species_matches_csv("cat,dog,sheep", "horse") is False


def test_csv_match_tolerates_spaces():
    """Some pushers may render `cat, dog` with a space — accept it."""
    assert species_matches_csv("cat, dog, sheep", "dog") is True


def test_csv_match_no_substring_collision():
    """'dog' must not match inside 'dogfish' if a future taxonomy value
    has overlapping prefix. We split on comma — exact atomic equality."""
    # Hypothetical bad-data row containing a value not in real taxonomy.
    assert species_matches_csv("dogfish", "dog") is False


def test_csv_match_empty_csv_treats_as_universal():
    """Empty species_csv = universal advice (auto_tag_species.py
    explicitly leaves it empty on generic-prevention chunks like
    'Feeding commercial diets or cooked food (65°C/10min)'). Sprint 7
    Fix B: include these in any species-filtered query so list-style
    queries surface the universal recommendations."""
    assert species_matches_csv("", "dog") is True
    assert species_matches_csv(None, "dog") is True
    # Empty species QUERY still returns False (defensive — see test below).


def test_csv_match_empty_species_query_returns_false():
    """Defensive: empty species hint shouldn't accidentally match
    every csv via empty-string-in-list semantics."""
    assert species_matches_csv("cat,dog", "") is False


# ──────────────── naive_extract_species ─────────────────────────────────────


def test_extract_cat_from_russian_query():
    assert naive_extract_species("Какая доза для кошки 4 кг?") == "cat"


def test_extract_cat_from_ukrainian_query():
    assert naive_extract_species("Доза для кота вагою 5 кг?") == "cat"


def test_extract_cat_from_english_query():
    assert naive_extract_species("What dose for a cat?") == "cat"


def test_extract_dog_from_puppy_synonym():
    """Life-stage collapse: щенок/puppy → dog per Phase 1 taxonomy invariant.
    Sprint 1 naive matcher hits the puppy/щен root."""
    assert naive_extract_species("Что давать щенку?") == "dog"


def test_extract_dog_from_ukrainian_цуценя():
    assert naive_extract_species("Що давати цуценя?") == "dog"


def test_extract_rabbit_from_russian():
    assert naive_extract_species("Доза для кролика 2 кг?") == "rabbit"


def test_extract_returns_none_when_no_species_mentioned():
    assert naive_extract_species("Сколько раз в год дегельминтизация?") is None


def test_extract_does_not_match_substring_inside_word():
    """`cat` must not match inside `category` etc."""
    assert naive_extract_species("Treatment category for parasites") is None
