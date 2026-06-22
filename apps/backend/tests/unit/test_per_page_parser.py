"""Phase 1 UX-polish §13 / FR-UX16 — per-page parse + merge tests.

The merge function is the most error-prone piece (self_ref renumbering).
These tests document the contract: after merge, every $ref resolves to
a unique item in the correct pool.

The streaming generator itself is tested at the integration level
(``test_parse_pdf_streaming.py``) because mocking Docling end-to-end
is more brittle than running it on a tiny real PDF.
"""

from __future__ import annotations

import pytest

from vetdoc.infrastructure.parsers.per_page_parser import (
    _ref_index,
    _ref_target_pool,
    _renumber_ref,
    _renumber_refs_inplace,
    _rewrite_prov_page_no,
    cleanup_shards,
    list_existing_shards,
    load_page_shard,
    merge_per_page_raw_json,
    shard_path_for,
    write_page_shard,
)


# ─────────────────── self-ref parsing helpers ────────────────────────────────


class TestRefParsing:
    def test_extracts_pool_from_canonical_ref(self):
        assert _ref_target_pool("#/texts/4") == "texts"
        assert _ref_target_pool("#/tables/0") == "tables"
        assert _ref_target_pool("#/pictures/12") == "pictures"
        assert _ref_target_pool("#/groups/3") == "groups"

    def test_unknown_pool_returns_none(self):
        assert _ref_target_pool("#/footnotes/5") is None
        assert _ref_target_pool("not-a-ref") is None
        assert _ref_target_pool("") is None
        assert _ref_target_pool(None) is None  # type: ignore[arg-type]

    def test_extracts_index(self):
        assert _ref_index("#/texts/0") == 0
        assert _ref_index("#/texts/47") == 47
        assert _ref_index("#/pictures/123") == 123

    def test_non_integer_index_returns_none(self):
        assert _ref_index("#/texts/foo") is None
        assert _ref_index("not-a-ref") is None


# ─────────────────── single-ref renumbering ─────────────────────────────────


class TestRenumberRef:
    def test_applies_pool_specific_offset(self):
        offsets = {"texts": 10, "tables": 3, "pictures": 5, "groups": 2}
        assert _renumber_ref("#/texts/0", offsets) == "#/texts/10"
        assert _renumber_ref("#/texts/5", offsets) == "#/texts/15"
        assert _renumber_ref("#/tables/2", offsets) == "#/tables/5"
        assert _renumber_ref("#/pictures/0", offsets) == "#/pictures/5"

    def test_zero_offset_preserves_ref(self):
        offsets = {p: 0 for p in ("texts", "tables", "pictures", "groups")}
        assert _renumber_ref("#/texts/5", offsets) == "#/texts/5"

    def test_unknown_ref_passes_through(self):
        offsets = {"texts": 10}
        assert _renumber_ref("not-a-ref", offsets) == "not-a-ref"
        assert _renumber_ref("#/unknown/0", offsets) == "#/unknown/0"


# ─────────────────── recursive renumber walker ──────────────────────────────


class TestRenumberRefsInPlace:
    def test_renumbers_self_ref_field(self):
        obj = {"self_ref": "#/texts/0", "text": "hello"}
        _renumber_refs_inplace(obj, {"texts": 5})
        assert obj["self_ref"] == "#/texts/5"
        assert obj["text"] == "hello"  # untouched

    def test_renumbers_dollar_ref_field(self):
        obj = {"children": [{"$ref": "#/texts/0"}, {"$ref": "#/tables/1"}]}
        _renumber_refs_inplace(obj, {"texts": 10, "tables": 3})
        assert obj["children"][0]["$ref"] == "#/texts/10"
        assert obj["children"][1]["$ref"] == "#/tables/4"

    def test_descends_into_nested_lists(self):
        obj = {
            "body": {
                "children": [
                    {"$ref": "#/texts/0"},
                    {"$ref": "#/pictures/0"},
                ]
            },
            "texts": [
                {"self_ref": "#/texts/0", "captions": ["#/texts/1"]},
            ],
        }
        _renumber_refs_inplace(obj, {"texts": 7, "pictures": 2})
        assert obj["body"]["children"][0]["$ref"] == "#/texts/7"
        assert obj["body"]["children"][1]["$ref"] == "#/pictures/2"
        assert obj["texts"][0]["self_ref"] == "#/texts/7"
        assert obj["texts"][0]["captions"][0] == "#/texts/8"

    def test_leaves_non_ref_strings_alone(self):
        obj = {"text": "Section 3.1 — Treatment", "label": "section_header"}
        _renumber_refs_inplace(obj, {"texts": 100})
        assert obj["text"] == "Section 3.1 — Treatment"
        assert obj["label"] == "section_header"


# ─────────────────── merge end-to-end ───────────────────────────────────────


class TestMergePerPageRawJson:
    def _page(
        self,
        *,
        texts: list[dict] | None = None,
        tables: list[dict] | None = None,
        pictures: list[dict] | None = None,
        groups: list[dict] | None = None,
        body_children: list[dict] | None = None,
    ) -> dict:
        return {
            "body": {"children": body_children or []},
            "texts": texts or [],
            "tables": tables or [],
            "pictures": pictures or [],
            "groups": groups or [],
        }

    def test_merge_unions_per_page_size_metadata(self):
        """Regression: the merged parsed.json MUST carry a ``pages`` map keyed
        by real page number with per-page ``size`` — image_crop / region
        re-parse read it. Before the fix the merge dropped it entirely and
        every re-parse failed with "page N metadata missing from parsed.json".
        """
        page1 = self._page(texts=[{"self_ref": "#/texts/0", "text": "p1"}])
        page1["pages"] = {"1": {"size": {"width": 595.0, "height": 842.0}, "page_no": 1}}
        page2 = self._page(texts=[{"self_ref": "#/texts/0", "text": "p2"}])
        page2["pages"] = {"2": {"size": {"width": 595.0, "height": 842.0}, "page_no": 2}}

        merged = merge_per_page_raw_json([page1, page2])

        assert set(merged["pages"].keys()) == {"1", "2"}
        assert merged["pages"]["2"]["size"]["height"] == 842.0

    def test_merge_tolerates_missing_pages_key(self):
        """A shard with no ``pages`` (e.g. a page Docling failed on) must not
        break the merge — it just contributes nothing to the map."""
        page = self._page(texts=[{"self_ref": "#/texts/0", "text": "x"}])
        merged = merge_per_page_raw_json([page])
        assert merged["pages"] == {}

    def test_merges_two_pages_with_unique_refs(self):
        """Canonical case: two pages, each with their own texts/body.
        After merge every self_ref unique, body.children point correctly."""
        page1 = self._page(
            texts=[
                {"self_ref": "#/texts/0", "text": "page 1 text 0"},
                {"self_ref": "#/texts/1", "text": "page 1 text 1"},
            ],
            body_children=[
                {"$ref": "#/texts/0"},
                {"$ref": "#/texts/1"},
            ],
        )
        page2 = self._page(
            texts=[
                {"self_ref": "#/texts/0", "text": "page 2 text 0"},
                {"self_ref": "#/texts/1", "text": "page 2 text 1"},
            ],
            body_children=[
                {"$ref": "#/texts/0"},
                {"$ref": "#/texts/1"},
            ],
        )

        merged = merge_per_page_raw_json([page1, page2])

        # 4 unique text items
        assert len(merged["texts"]) == 4
        refs = [t["self_ref"] for t in merged["texts"]]
        assert refs == ["#/texts/0", "#/texts/1", "#/texts/2", "#/texts/3"]

        # body.children = 4 entries pointing to those 4 items in order
        assert [c["$ref"] for c in merged["body"]["children"]] == [
            "#/texts/0", "#/texts/1", "#/texts/2", "#/texts/3",
        ]

        # Content preserved
        assert merged["texts"][0]["text"] == "page 1 text 0"
        assert merged["texts"][2]["text"] == "page 2 text 0"
        assert merged["texts"][3]["text"] == "page 2 text 1"

    def test_mixed_pools_renumber_independently(self):
        """Pool offsets are per-pool — adding 2 texts on page 1 doesn't
        affect picture/table numbering on page 2."""
        page1 = self._page(
            texts=[{"self_ref": "#/texts/0", "text": "t1"}],
            tables=[{"self_ref": "#/tables/0"}],
            pictures=[{"self_ref": "#/pictures/0"}, {"self_ref": "#/pictures/1"}],
        )
        page2 = self._page(
            texts=[{"self_ref": "#/texts/0", "text": "t2"}],
            tables=[{"self_ref": "#/tables/0"}, {"self_ref": "#/tables/1"}],
            pictures=[{"self_ref": "#/pictures/0"}],
        )

        merged = merge_per_page_raw_json([page1, page2])

        assert [t["self_ref"] for t in merged["texts"]] == ["#/texts/0", "#/texts/1"]
        assert [t["self_ref"] for t in merged["tables"]] == [
            "#/tables/0", "#/tables/1", "#/tables/2",
        ]
        assert [p["self_ref"] for p in merged["pictures"]] == [
            "#/pictures/0", "#/pictures/1", "#/pictures/2",
        ]

    def test_caption_refs_renumber_consistently(self):
        """Table captions point to text items; renumbering must apply
        both to the table's self_ref AND the caption $refs inside it."""
        page1 = self._page(
            texts=[{"self_ref": "#/texts/0", "text": "Table 1 caption"}],
            tables=[
                {
                    "self_ref": "#/tables/0",
                    "captions": [{"$ref": "#/texts/0"}],
                },
            ],
            body_children=[{"$ref": "#/tables/0"}],
        )
        page2 = self._page(
            texts=[{"self_ref": "#/texts/0", "text": "Table 2 caption"}],
            tables=[
                {
                    "self_ref": "#/tables/0",
                    "captions": [{"$ref": "#/texts/0"}],
                },
            ],
            body_children=[{"$ref": "#/tables/0"}],
        )

        merged = merge_per_page_raw_json([page1, page2])

        # Caption refs must point to the renumbered text items.
        assert merged["tables"][0]["captions"][0]["$ref"] == "#/texts/0"
        assert merged["tables"][1]["captions"][0]["$ref"] == "#/texts/1"

    def test_group_children_refs_renumber(self):
        """Docling groups (lists, etc) reference their member items via
        children $refs — these must renumber too."""
        page1 = self._page(
            texts=[
                {"self_ref": "#/texts/0"},
                {"self_ref": "#/texts/1"},
            ],
            groups=[
                {
                    "self_ref": "#/groups/0",
                    "label": "list",
                    "children": [{"$ref": "#/texts/0"}, {"$ref": "#/texts/1"}],
                }
            ],
            body_children=[{"$ref": "#/groups/0"}],
        )
        page2 = self._page(
            texts=[
                {"self_ref": "#/texts/0"},
                {"self_ref": "#/texts/1"},
            ],
            groups=[
                {
                    "self_ref": "#/groups/0",
                    "label": "list",
                    "children": [{"$ref": "#/texts/0"}, {"$ref": "#/texts/1"}],
                }
            ],
            body_children=[{"$ref": "#/groups/0"}],
        )

        merged = merge_per_page_raw_json([page1, page2])

        group1, group2 = merged["groups"]
        assert group1["self_ref"] == "#/groups/0"
        assert [c["$ref"] for c in group1["children"]] == ["#/texts/0", "#/texts/1"]
        assert group2["self_ref"] == "#/groups/1"
        assert [c["$ref"] for c in group2["children"]] == ["#/texts/2", "#/texts/3"]

    def test_empty_input_returns_empty_skeleton(self):
        merged = merge_per_page_raw_json([])
        assert merged == {
            "body": {"children": []},
            "texts": [], "tables": [], "pictures": [], "groups": [],
            "pages": {},
        }

    def test_pages_with_no_body_or_pools_dont_break_merge(self):
        """Defensive: a page with missing pool keys should be treated as empty."""
        page_sparse = {"body": {"children": []}}  # no texts/tables/pictures/groups
        page_full = self._page(
            texts=[{"self_ref": "#/texts/0", "text": "hi"}],
            body_children=[{"$ref": "#/texts/0"}],
        )

        merged = merge_per_page_raw_json([page_sparse, page_full])

        assert merged["texts"][0]["self_ref"] == "#/texts/0"
        assert merged["body"]["children"][0]["$ref"] == "#/texts/0"

    def test_input_data_not_mutated(self):
        """merge must not mutate caller's input — work on deep copies."""
        page1 = self._page(
            texts=[{"self_ref": "#/texts/0", "text": "original"}],
            body_children=[{"$ref": "#/texts/0"}],
        )
        page2 = self._page(
            texts=[{"self_ref": "#/texts/0", "text": "original-p2"}],
            body_children=[{"$ref": "#/texts/0"}],
        )
        # snapshot before merge
        before_p2 = page2["texts"][0]["self_ref"]

        merge_per_page_raw_json([page1, page2])

        # page2 still has its original self_ref — not mutated to #/texts/1.
        assert page2["texts"][0]["self_ref"] == before_p2 == "#/texts/0"

    def test_body_children_preserve_page_order(self):
        """Page order matters — merged body.children = concat in page order."""
        page1 = self._page(
            texts=[{"self_ref": "#/texts/0"}],
            body_children=[{"$ref": "#/texts/0", "marker": "p1"}],
        )
        page2 = self._page(
            texts=[{"self_ref": "#/texts/0"}],
            body_children=[{"$ref": "#/texts/0", "marker": "p2"}],
        )
        page3 = self._page(
            texts=[{"self_ref": "#/texts/0"}],
            body_children=[{"$ref": "#/texts/0", "marker": "p3"}],
        )

        merged = merge_per_page_raw_json([page1, page2, page3])
        markers = [c["marker"] for c in merged["body"]["children"]]
        assert markers == ["p1", "p2", "p3"]

    def test_every_body_ref_resolves_to_a_pool_item(self):
        """The strongest correctness invariant: after merge, every $ref
        in body.children points to a self_ref in one of the pools."""
        page1 = self._page(
            texts=[{"self_ref": "#/texts/0"}, {"self_ref": "#/texts/1"}],
            pictures=[{"self_ref": "#/pictures/0"}],
            body_children=[
                {"$ref": "#/texts/0"},
                {"$ref": "#/pictures/0"},
                {"$ref": "#/texts/1"},
            ],
        )
        page2 = self._page(
            texts=[{"self_ref": "#/texts/0"}],
            pictures=[{"self_ref": "#/pictures/0"}],
            body_children=[
                {"$ref": "#/texts/0"},
                {"$ref": "#/pictures/0"},
            ],
        )

        merged = merge_per_page_raw_json([page1, page2])

        all_self_refs: set[str] = set()
        for pool in ("texts", "tables", "pictures", "groups"):
            for item in merged.get(pool) or []:
                all_self_refs.add(item["self_ref"])

        for child in merged["body"]["children"]:
            ref = child.get("$ref")
            assert ref in all_self_refs, (
                f"Body child {ref} not found in any pool. "
                f"Pools: {sorted(all_self_refs)}"
            )


# ─────────────────── FR-UX21: per-page shard checkpoint ─────────────────────


class TestPerPageShards:
    """Per-page raw_json shards persist incremental progress to disk so
    parse_pdf can resume after a crash without re-parsing earlier pages."""

    def test_shard_path_format_zero_padded(self, tmp_path):
        """Page numbers zero-padded to 4 digits so file listings sort
        correctly across 1000+ page textbooks."""
        path = shard_path_for(tmp_path, 1)
        assert path.name == "page_0001.json"
        assert path.parent.name == "per_page"
        assert shard_path_for(tmp_path, 42).name == "page_0042.json"
        assert shard_path_for(tmp_path, 1608).name == "page_1608.json"

    def test_write_and_load_roundtrip(self, tmp_path):
        """Write then load returns the same dict — verifies JSON
        serialisation handles vetdoc's content (Unicode UA / RU
        text, nested structures)."""
        raw = {
            "self_ref": "#/texts/0",
            "text": "Доза амоксициліну для кота 4 кг",  # UA text
            "metadata": {"page": 42, "tables": []},
        }
        write_page_shard(tmp_path, 42, raw)
        loaded = load_page_shard(shard_path_for(tmp_path, 42))
        assert loaded == raw

    def test_write_overwrites_existing_shard_atomically(self, tmp_path):
        """If a shard already exists (re-parse of a single page), write
        replaces it atomically — never leaves a half-written file."""
        write_page_shard(tmp_path, 5, {"version": 1})
        write_page_shard(tmp_path, 5, {"version": 2})
        loaded = load_page_shard(shard_path_for(tmp_path, 5))
        assert loaded == {"version": 2}

    def test_list_existing_shards_returns_page_no_map(self, tmp_path):
        """Resume path reads this to build skip_pages set + load order."""
        write_page_shard(tmp_path, 1, {"p": 1})
        write_page_shard(tmp_path, 5, {"p": 5})
        write_page_shard(tmp_path, 42, {"p": 42})
        out = list_existing_shards(tmp_path)
        assert set(out.keys()) == {1, 5, 42}
        assert all(p.exists() for p in out.values())

    def test_list_existing_shards_ignores_malformed_filenames(self, tmp_path):
        """Defensive: stray .json files in per_page/ (debug exports etc)
        don't break shard listing."""
        write_page_shard(tmp_path, 1, {"p": 1})
        shard_dir = tmp_path / "per_page"
        (shard_dir / "notes.json").write_text("{}")
        (shard_dir / "page_oops.json").write_text("{}")
        out = list_existing_shards(tmp_path)
        assert set(out.keys()) == {1}  # only properly-named shard

    def test_list_existing_shards_empty_when_directory_missing(self, tmp_path):
        out = list_existing_shards(tmp_path)
        assert out == {}

    def test_cleanup_shards_drops_all_files(self, tmp_path):
        """At parse_pdf success, parsed.json supersedes shards — cleanup
        frees disk + ensures next run doesn't think a new doc is resumable."""
        write_page_shard(tmp_path, 1, {"p": 1})
        write_page_shard(tmp_path, 2, {"p": 2})
        write_page_shard(tmp_path, 3, {"p": 3})
        deleted = cleanup_shards(tmp_path)
        assert deleted == 3
        assert list_existing_shards(tmp_path) == {}

    def test_cleanup_shards_idempotent_when_no_shards(self, tmp_path):
        """Clean start path calls cleanup_shards even when nothing exists."""
        deleted = cleanup_shards(tmp_path)
        assert deleted == 0


class TestSkipPagesParameter:
    """parse_pdf_per_page accepts a skip_pages set for resume mode.
    Skipped pages have NO Docling call (saves ~5-10 sec/page) AND no
    yield (caller's loop body doesn't execute for them)."""

    def test_skip_set_excludes_pages_from_yield(self, tmp_path, monkeypatch):
        """Build a 5-page synthetic PDF, skip pages {2, 4}, verify only
        {1, 3, 5} yield."""
        from vetdoc.infrastructure.parsers.per_page_parser import (
            parse_pdf_per_page,
        )

        # Mock DoclingParser to avoid actual Docling invocation — we only
        # care about generator control flow here.
        from vetdoc.infrastructure.parsers import per_page_parser as ppp_mod
        from unittest.mock import MagicMock, patch

        # Build a 5-page PDF via the test helper used elsewhere in this file.
        import pypdf
        pdf = pypdf.PdfWriter()
        for _ in range(5):
            pdf.add_blank_page(width=595, height=842)
        pdf_path = tmp_path / "five.pdf"
        with open(pdf_path, "wb") as fh:
            pdf.write(fh)

        # Mock DoclingParser to return a trivial ParsedDocument
        from vetdoc.infrastructure.parsers.docling_parser import (
            ParsedDocument, ParsedPage,
        )

        def mock_parse(self, pdf_path):
            return ParsedDocument(
                page_count=1,
                pages=[ParsedPage(page_number=1, text="x", markdown="")],
                full_markdown="x",
                raw_json={"texts": [], "tables": [], "pictures": [], "groups": [], "body": {"children": []}},
            )

        with patch.object(ppp_mod.DoclingParser, "parse", mock_parse):
            yielded_pages = []
            for result in parse_pdf_per_page(
                pdf_path,
                do_ocr=False,
                ocr_langs="eng",
                skip_pages={2, 4},
            ):
                yielded_pages.append(result.page_no)

        assert yielded_pages == [1, 3, 5]

    def test_skip_pages_none_is_no_skip(self, tmp_path, monkeypatch):
        """Default skip_pages=None → all pages yield (backwards compat)."""
        from vetdoc.infrastructure.parsers.per_page_parser import (
            parse_pdf_per_page,
        )
        from vetdoc.infrastructure.parsers import per_page_parser as ppp_mod
        from unittest.mock import patch
        import pypdf

        pdf = pypdf.PdfWriter()
        for _ in range(3):
            pdf.add_blank_page(width=595, height=842)
        pdf_path = tmp_path / "three.pdf"
        with open(pdf_path, "wb") as fh:
            pdf.write(fh)

        from vetdoc.infrastructure.parsers.docling_parser import (
            ParsedDocument, ParsedPage,
        )

        def mock_parse(self, pdf_path):
            return ParsedDocument(
                page_count=1,
                pages=[ParsedPage(page_number=1, text="x", markdown="")],
                full_markdown="x",
                raw_json={"texts": [], "tables": [], "pictures": [], "groups": [], "body": {"children": []}},
            )

        with patch.object(ppp_mod.DoclingParser, "parse", mock_parse):
            yielded = list(parse_pdf_per_page(
                pdf_path,
                do_ocr=False,
                ocr_langs="eng",
            ))

        assert [r.page_no for r in yielded] == [1, 2, 3]


class TestRewriteProvPageNo:
    def test_rekeys_single_page_pages_map_to_real_page_no(self):
        """Docling numbers the lone page in a single-page parse "1"; the
        rewrite must re-key it to the real document page number so the merge
        can union it without collisions."""
        raw = {
            "texts": [{"self_ref": "#/texts/0", "prov": [{"page_no": 1}]}],
            "pages": {"1": {"size": {"width": 595.0, "height": 842.0}, "page_no": 1}},
        }
        _rewrite_prov_page_no(raw, 7)

        assert list(raw["pages"].keys()) == ["7"]
        assert raw["pages"]["7"]["page_no"] == 7
        assert raw["pages"]["7"]["size"]["height"] == 842.0
        assert raw["texts"][0]["prov"][0]["page_no"] == 7

    def test_no_pages_key_is_noop(self):
        raw = {"texts": [{"self_ref": "#/texts/0", "prov": [{"page_no": 1}]}]}
        _rewrite_prov_page_no(raw, 3)
        assert "pages" not in raw
        assert raw["texts"][0]["prov"][0]["page_no"] == 3
