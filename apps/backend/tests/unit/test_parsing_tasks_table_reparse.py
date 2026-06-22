"""FR-QA11 regression: reparse_region(expected_type=table) routes through
VLM (table_image prompt), not OCR.

Pre-2026-05-24 behaviour: tables hard-coded ``processing_mode=ocr_only`` →
tesseract returned a flat paragraph, so render_table_to_markdown was never
applied and footnote unfold was unreachable for any reparsed table region
(visible bug: dermatology doc bbd3fd9a page 15, `Вид*` cell + `*
Ліпідонезалежні…` body-text footnote — marker stayed bare).

The new mode-resolution logic adds ``"table"`` to the VLM-routing set when
the caller passes ``processing_mode="auto"`` (default). OCR remains
available as an explicit override.
"""

from __future__ import annotations

import importlib

from vetdoc.infrastructure.vlm.prompts import _PROMPTS, get_prompt_for_kind


def _resolve_auto_mode(expected_type: str) -> str:
    """Mirror of the mode-resolution block at parsing_tasks.reparse_region
    step 2, expressed as a pure helper so we can unit-test the routing
    without standing up Celery + Bedrock. If the production block ever
    drifts from this set, the test below catches it via the snapshot
    assertion."""
    vlm_types = {
        "flowchart", "chart", "picture", "diagram",
        "procedure", "matrix", "conditional_dosing",
        "differential", "correlation", "life_cycle",
        "geographic_distribution",
        "table",
    }
    return "vlm_describe" if expected_type in vlm_types else "ocr_only"


class TestReparseTableRoutesViaVLM:
    def test_auto_mode_routes_table_to_vlm(self):
        """Default ``processing_mode="auto"`` + ``expected_type="table"`` →
        VLM (was: OCR)."""
        assert _resolve_auto_mode("table") == "vlm_describe"

    def test_auto_mode_routes_paragraph_to_ocr(self):
        """Plain paragraph still goes through OCR — nothing structured to
        extract, VLM would be wasteful."""
        assert _resolve_auto_mode("paragraph") == "ocr_only"

    def test_auto_mode_routes_flowchart_to_vlm(self):
        """Sanity: existing VLM types still resolve to VLM."""
        assert _resolve_auto_mode("flowchart") == "vlm_describe"


class TestReparseTablePromptShape:
    """The ``table_image`` VLM prompt must instruct the model to INLINE
    footnotes into cells (FR-QA11) — otherwise the curator gets a Markdown
    table with a separate footnote block, defeating the whole point of
    routing tables through VLM in the first place."""

    def test_table_image_prompt_mentions_markdown_table(self):
        prompt = _PROMPTS["table_image"]
        assert "Markdown table" in prompt
        assert "|" in prompt  # GFM separator hint

    def test_table_image_prompt_mentions_footnote_handling(self):
        """The prompt must explicitly cover footnote markers AND tell the
        model to fold them into cells, not list them below the table."""
        prompt = _PROMPTS["table_image"].lower()
        assert "footnote" in prompt
        # Must instruct model to inline INTO cells.
        assert "inline" in prompt or "into the cell" in prompt
        # Must explicitly forbid the "separate block below the table" shape.
        assert "separate block" in prompt or "below the markdown table" in prompt

    def test_get_prompt_for_kind_table_returns_table_image_prompt(self):
        """``get_prompt_for_kind("table")`` must route to the ``table_image``
        prompt entry via the Docling-label map. Without this the VLM call
        from reparse_region would fall back to the generic "default" prompt."""
        prompt = get_prompt_for_kind("table")
        assert prompt == _PROMPTS["table_image"]


class TestReparseTableSourceSnapshot:
    """Snapshot-style check: the production block in parsing_tasks must
    contain the literal token ``"table"`` inside the auto→VLM set. If
    someone removes it (or refactors the block away), this test surfaces
    the drift loudly so the OCR-default regression doesn't sneak back in."""

    def test_table_in_vlm_types_in_reparse_region(self):
        from pathlib import Path
        src = Path(
            importlib.import_module(
                "vetdoc.workers.parsing_tasks",
            ).__file__
        ).read_text(encoding="utf-8")
        # Both blocks (fresh reparse_region + apply_region_hints replay) must
        # contain "table" inside their vlm_types set declarations.
        occurrences = src.count('"table",\n                "flowchart"') + \
                      src.count('"table",\n            "flowchart"')
        # We expect "table" appearing inside vlm_types — looser check:
        # count distinct vlm_types declarations and make sure each contains "table".
        chunks = src.split("vlm_types = {")
        # First chunk is everything before the first declaration; later chunks
        # start INSIDE a set literal.
        for i, chunk in enumerate(chunks[1:], start=1):
            head = chunk.split("}")[0]
            assert '"table"' in head, (
                f"vlm_types declaration #{i} is missing \"table\" — "
                f"FR-QA11 regression. Block head: {head!r}"
            )
        # And there must be at least two declarations (reparse_region +
        # apply_region_hints replay).
        assert len(chunks) - 1 >= 2, (
            f"expected ≥2 vlm_types declarations, found {len(chunks) - 1}"
        )
