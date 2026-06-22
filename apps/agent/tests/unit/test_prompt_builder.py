"""Sprint 2: system prompt builder + chunks block rendering.

The prompt is the highest-leverage piece of the agent — small wording
changes can swing refusal rate or hallucination rate by 10%+. Tests
lock the WIRE FORMAT (placeholders filled, structure intact); review
of the actual phrasing happens during human reading of the templates.
"""

from __future__ import annotations

import pytest

from vetdoc_agent.core.prompt import (
    build_system_prompt,
    render_chunks_block,
    render_history_block,
)
from vetdoc_agent.core.retriever import RetrievedChunk


def _chunk(
    id_: str,
    *,
    text: str = "Some chunk content here.",
    title: str = "Worm Control",
    heading: str = "Cestodes / E. granulosus",
    page_start: int = 14,
    page_end: int = 14,
    content_type: str = "text",
    pulled_as_master: bool = False,
    triggered_by_child: str | None = None,
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=id_,
        document=text,
        metadata={
            "document_title": title,
            "heading_path": heading,
            "page_start": page_start,
            "page_end": page_end,
            "content_type": content_type,
        },
        distance=0.1,
        pulled_as_master=pulled_as_master,
        triggered_by_child=triggered_by_child,
    )


# ── render_chunks_block ─────────────────────────────────────────────────────


def test_chunks_block_emits_one_block_per_chunk():
    chunks = [_chunk("c1"), _chunk("c2", text="another piece")]
    out = render_chunks_block(chunks)
    assert "--- Chunk 1" in out
    assert "--- Chunk 2" in out
    assert "Some chunk content here." in out
    assert "another piece" in out


def test_chunks_block_includes_title_heading_page_range_in_source_tag():
    chunks = [_chunk("c1", title="My Book", heading="Chapter 3",
                     page_start=10, page_end=12)]
    out = render_chunks_block(chunks)
    assert "Source: [My Book, Chapter 3, p.10-12]" in out


def test_chunks_block_marks_master_pulled_via_hierarchy():
    """LLM needs to know which chunk is a CONTEXT pull-up vs a primary
    citable fact. The MASTER ↑ tag tells it not to cite the master as
    its own page when the actual answer comes from a child."""
    chunks = [
        _chunk("child1", content_type="structured_geographic_distribution_area"),
        _chunk("master1", pulled_as_master=True, triggered_by_child="child1",
               content_type="structured_geographic_distribution_master"),
    ]
    out = render_chunks_block(chunks)
    assert "[MASTER ↑ context for retrieved child child1]" in out


def test_chunks_block_handles_empty_list():
    """Sprint 2 caller never passes empty (refusal short-circuit handles
    that), but the function itself stays total."""
    assert render_chunks_block([]) == ""


def test_chunks_block_handles_missing_metadata_gracefully():
    chunk = RetrievedChunk(
        chunk_id="c1", document="text",
        metadata={},  # bare-empty metadata
        distance=0.1,
    )
    out = render_chunks_block([chunk])
    # Falls back to "Unknown" title + empty heading + ? pages — no crash
    assert "--- Chunk 1" in out
    assert "Unknown" in out
    assert "p.?-?" in out


# ── render_history_block (Sprint 6 will populate) ───────────────────────────


def test_history_block_is_empty_for_no_history():
    assert render_history_block([]) == ""


def test_history_block_formats_prior_turns():
    history = [
        {"role": "user", "content": "Доза для собаки?"},
        {"role": "assistant", "content": "Уточніть препарат."},
    ]
    out = render_history_block(history)
    assert "Conversation history" in out
    assert "[USER]: Доза для собаки?" in out
    assert "[ASSISTANT]: Уточніть препарат." in out
    # Trailing newlines so the next block in the prompt starts cleanly.
    assert out.endswith("\n\n")


# ── build_system_prompt (integration of the above) ──────────────────────────


@pytest.mark.parametrize("lang,marker", [
    ("uk", "ВИКЛЮЧНО на основі наданих фрагментів"),
    ("en", "ONLY based on the provided knowledge base fragments"),
])
def test_build_emits_target_language_template(lang, marker):
    chunks = [_chunk("c1")]
    prompt = build_system_prompt(query="hello", chunks=chunks, output_language=lang)
    assert marker in prompt


def test_build_includes_query_at_the_end():
    chunks = [_chunk("c1")]
    prompt = build_system_prompt(
        query="Доза амоксициліну?", chunks=chunks, output_language="uk",
    )
    # Question goes after chunks block per template
    assert prompt.rstrip().endswith("Доза амоксициліну?")


def test_build_includes_chunks_block_in_prompt():
    chunks = [_chunk("c1", text="distinctive marker xyz123")]
    prompt = build_system_prompt(
        query="q", chunks=chunks, output_language="uk",
    )
    assert "distinctive marker xyz123" in prompt
    assert "--- Chunk 1" in prompt


def test_build_with_empty_chunks_renders_no_fragments_marker():
    """Sprint 2 short-circuits before calling LLM on zero chunks, but
    if a future caller passes [], the prompt must still be valid (not
    a placeholder substitution error)."""
    prompt = build_system_prompt(query="q", chunks=[], output_language="uk")
    assert "(no fragments retrieved)" in prompt


def test_build_uk_template_enforces_ua_only_output_rule():
    """FR-4: prompt must explicitly tell the LLM to ANSWER IN UA even
    if the user's question was in another language. This rule lifted
    100% compliance from ~70% in the benchmark."""
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="uk")
    assert "ОБОВ'ЯЗКОВО" in prompt or "обов'язково" in prompt.lower()
    assert "українською" in prompt
    assert "навіть якщо питання було іншою мовою" in prompt


def test_build_en_template_enforces_en_only_output_rule():
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="en")
    assert "MANDATORY" in prompt
    assert "English ONLY" in prompt
    assert "even if the user's question was in another language" in prompt


def test_build_emits_fr2a_ignore_pointers_rule():
    """FR-2a: prompt must tell the LLM not to echo `(Table N)` /
    `(Figure X)` refs from chunks."""
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="uk")
    # English markers preserved in UA template — that's intentional,
    # they're meta-instructions about content, not user-facing text.
    assert "Figure 5" in prompt
    assert "Table 2A" in prompt


def test_build_uk_template_includes_diagnosis_disclaimer():
    """Rule 5 — must end with vet disclaimer."""
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="uk")
    assert "Остаточний діагноз може встановити лише ветеринарний лікар" in prompt


def test_build_en_template_includes_diagnosis_disclaimer():
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="en")
    assert "Only a veterinarian can establish a final diagnosis" in prompt


def test_build_uk_rule2_forbids_other_species_for_reference():
    """Rule 2 (hardened): when asked about species X and only other species
    exist, the model must refuse and NOT list other species' doses 'for
    reference' — the legal-risk leak surfaced in the parrot demo."""
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="uk")
    assert "Категорично заборонено" in prompt
    assert "для довідки" in prompt


def test_build_en_rule2_forbids_other_species_for_reference():
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="en")
    assert "strictly forbidden" in prompt
    assert "for reference" in prompt


def test_build_uk_rule5_forbids_trailing_advice_after_disclaimer():
    """Rule 5 (hardened): nothing after the disclaimer line — no extra
    'consult a vet' padding that confuses the clinic operator."""
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="uk")
    assert "Після цього рядка НЕ додавай" in prompt


def test_build_en_rule5_forbids_trailing_advice_after_disclaimer():
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="en")
    assert "Add NOTHING after that line" in prompt


def test_build_uk_template_includes_anti_overwhelm_rule():
    """Rule 7 (Sprint 7 round 3) — many fragments are normal, model must
    still synthesise an answer instead of refusing under load. Critical
    for multi-book corpora where broad queries pull 80+ chunks."""
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="uk")
    assert "Кількість фрагментів" in prompt
    # Must explicitly disclaim the failure mode we're addressing.
    assert "80+ фрагментів" in prompt
    assert "інформація відсутня" in prompt.lower()


def test_build_en_template_includes_anti_overwhelm_rule():
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="en")
    assert "Fragment count is NOT a reason to refuse" in prompt
    assert "80+ fragments" in prompt
    assert "Information not available" in prompt


def test_build_uk_template_includes_table_handling_rule():
    """Rule 8 (Sprint 7 round 4) — TABLE chunks must be walked row-by-row,
    not summarised. Triggered by the page-10 ADDITIONAL TREATMENTS table
    case where Haiku omitted pregnant queens / lactating queens / catteries
    / children-household rows even though the chunk was retrieved."""
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="uk")
    assert "ТАБЛИЦІ" in prompt
    assert "Pregnant queens" in prompt
    assert "Lactating queens" in prompt


def test_build_en_template_includes_table_handling_rule():
    prompt = build_system_prompt(query="q", chunks=[_chunk("c1")],
                                 output_language="en")
    assert "TABLES" in prompt
    assert "walk EVERY row" in prompt
    assert "Pregnant queens" in prompt
