"""Phase 1 UX-polish §13 / FR-UX15 + FR-UX16 — per-page streaming parser.

This module wraps the existing ``DoclingParser`` (which still operates
on a whole PDF file) and turns it into a generator that yields
**one parsed page at a time**, freeing memory between iterations.

Why per-page streaming:
  * ``Docling.parse(full_pdf)`` holds rasterized bitmaps + OCR
    intermediates + layout-model state for ALL pages simultaneously.
    On a 354-page book like BSAVA this peaks at ~8 GiB, OOM'ing
    the worker container.
  * Per-page parsing keeps Docling's layout model resident in the
    worker process (~1 GiB), but allocates and frees per-page state
    on every iteration. Memory bounded to ~3 GiB regardless of PDF
    length — works the same for 50-page guidelines and 1500-page
    textbooks. Matches the FineReader pattern circa 2000-something:
    one page in, recognize, save, free, next page.

The merge step (``merge_per_page_raw_json``) re-numbers every
``self_ref`` and ``$ref`` pointer so the final aggregated
``parsed.raw_json`` is structurally identical to what a single
``Docling.parse(whole_pdf)`` call would have produced. This means
the rest of the pipeline (classifier, chunker, parse_review API)
doesn't have to know about the streaming detail.

INV-1 preserved: ``parse_pdf`` flips ``status='parsed'`` only after
the full merge succeeds; partial progress lives in ``parse_pages``
rows that are committed per page (FR-UX17 failure isolation).
"""

from __future__ import annotations

import gc
import json
import logging
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pypdf

from vetdoc.infrastructure.parsers.docling_parser import (
    DoclingParser,
    ParsedDocument,
    ParsedPage,
)

logger = logging.getLogger(__name__)


@dataclass
class PerPageResult:
    """One page's worth of Docling output, ready to be aggregated."""
    page_no: int  # 1-based, real document page number
    raw_json: dict[str, Any]  # Docling's parsed.raw_json for this page only
    parsed_page: ParsedPage  # extracted page object (used for QA + ParsePageORM)
    full_md: str
    error: str | None = None  # set when this page raised during parse


@dataclass
class PerPageParseSummary:
    """Returned by the aggregator after consuming the whole generator."""
    raw_json: dict[str, Any]
    pages: list[ParsedPage] = field(default_factory=list)
    full_markdown: str = ""
    pages_succeeded: int = 0
    pages_failed: int = 0


def _split_pdf_to_single_page(
    source_pdf: Path,
    page_index: int,
    out_path: Path,
) -> None:
    """Write a single-page PDF containing only ``page_index`` (0-based)
    from ``source_pdf`` to ``out_path``.

    pypdf.PdfWriter handles cross-page references (fonts, images) by
    embedding what the page needs and dropping the rest. The output
    is a valid standalone PDF that Docling can parse independently.
    """
    reader = pypdf.PdfReader(str(source_pdf))
    if page_index < 0 or page_index >= len(reader.pages):
        raise IndexError(
            f"page_index {page_index} out of range (PDF has {len(reader.pages)} pages)"
        )
    writer = pypdf.PdfWriter()
    writer.add_page(reader.pages[page_index])
    with open(out_path, "wb") as fh:
        writer.write(fh)


def parse_pdf_per_page(
    pdf_path: Path | str,
    *,
    do_ocr: bool,
    ocr_langs: str,
    progress_callback: Callable[[int, int], None] | None = None,
    skip_pages: set[int] | None = None,
) -> Iterator[PerPageResult]:
    """Stream-parse a PDF page-by-page, yielding ``PerPageResult`` for
    each successfully parsed page.

    Args:
      pdf_path: source PDF on disk.
      do_ocr: passed to ``DoclingParser`` — False for text-PDF fast path
        (FR-UX14), True for scan-PDF.
      ocr_langs: Tesseract language combo (e.g. "eng+ukr").
      progress_callback: optional ``(current, total) → None`` invoked
        before yielding each page. Useful for ``parse_pdf`` to update
        the Celery PROGRESS state + ``documents.parse_progress`` heartbeat.
      skip_pages: optional 1-based page numbers to SKIP entirely (no
        pypdf split, no Docling call, no yield). Used by parse_pdf on
        resume after a crash — pages whose raw_json shard already exists
        on disk are skipped, saving ~5-10 sec/page. Without resume,
        re-parsing a 1500-page textbook from scratch takes 2-3 hours.

    Yields ``PerPageResult`` per page (excluding skipped ones). On per-page
    exception, yields a result with ``error`` set and continues to the
    next page (FR-UX17).

    Memory bound: ~1 GiB Docling model resident + ~500MB-1GiB per-page
    peak. After each yield, the caller (or this loop's `gc.collect`)
    releases the per-page allocations.
    """
    src_path = Path(pdf_path)
    parser = DoclingParser(ocr_langs=ocr_langs, do_ocr=do_ocr)

    reader = pypdf.PdfReader(str(src_path))
    total_pages = len(reader.pages)
    # Close pypdf reader — we only needed the count. Each iteration
    # opens a fresh reader to extract its one page.
    del reader
    gc.collect()

    skip_set = skip_pages or set()
    if skip_set:
        logger.info(
            "per-page parse: resuming, skipping %d pages already on disk",
            len(skip_set),
        )

    for i in range(total_pages):
        page_no = i + 1  # 1-based for downstream code (parse_pages.page_number)

        # Resume optimisation — page already processed in a previous run.
        # Caller (parse_pdf) loads its raw_json shard from disk instead.
        if page_no in skip_set:
            if progress_callback is not None:
                try:
                    progress_callback(page_no, total_pages)
                except Exception:  # noqa: BLE001
                    pass
            continue

        if progress_callback is not None:
            try:
                progress_callback(page_no, total_pages)
            except Exception as cb_exc:  # noqa: BLE001 — never let callback kill parse
                logger.warning(
                    "per-page parse: progress_callback raised on page %d: %s",
                    page_no, cb_exc,
                )

        with tempfile.TemporaryDirectory(prefix=f"vetdoc-page-{page_no}-") as tmpdir:
            tmp_pdf = Path(tmpdir) / f"page_{page_no}.pdf"
            try:
                _split_pdf_to_single_page(src_path, i, tmp_pdf)
            except Exception as exc:  # noqa: BLE001 — defensive: bad pypdf split
                logger.warning(
                    "per-page parse: pypdf split failed for page %d: %s",
                    page_no, exc,
                )
                yield PerPageResult(
                    page_no=page_no,
                    raw_json={},
                    parsed_page=ParsedPage(page_number=page_no, text="", markdown=""),
                    full_md="",
                    error=f"pypdf split: {type(exc).__name__}: {str(exc)[:200]}",
                )
                continue

            try:
                parsed: ParsedDocument = parser.parse(tmp_pdf)
            except Exception as exc:  # noqa: BLE001 — Docling can raise on bad page
                logger.warning(
                    "per-page parse: Docling raised on page %d: %s",
                    page_no, exc,
                )
                yield PerPageResult(
                    page_no=page_no,
                    raw_json={},
                    parsed_page=ParsedPage(page_number=page_no, text="", markdown=""),
                    full_md="",
                    error=f"Docling: {type(exc).__name__}: {str(exc)[:200]}",
                )
                # gc to help reclaim Docling buffers before the next iteration.
                gc.collect()
                continue

            # Docling returned page numbered "1" because it sees only one
            # page; rewrite to the real document page number so downstream
            # code (parse_pages, parsed.json prov fields) sees correct values.
            if parsed.pages:
                pp = parsed.pages[0]
                pp.page_number = page_no
                parsed_page = pp
            else:
                parsed_page = ParsedPage(page_number=page_no, text="", markdown="")

            # Re-stamp prov.page_no everywhere in raw_json (it's still 1
            # from Docling's perspective; the merge expects real page_no).
            _rewrite_prov_page_no(parsed.raw_json, page_no)

            yield PerPageResult(
                page_no=page_no,
                raw_json=parsed.raw_json,
                parsed_page=parsed_page,
                full_md=parsed.full_markdown,
                error=None,
            )

        # Force-release per-page memory before next iteration. The temp
        # PDF is gone (with-block); Docling's internal buffers should be
        # eligible for GC once `parsed` goes out of scope on the next
        # iteration's variable rebind.
        gc.collect()


def _rewrite_prov_page_no(raw_json: dict[str, Any], real_page_no: int) -> None:
    """Walk all texts/tables/pictures/groups in raw_json and set
    ``prov[0].page_no = real_page_no``. Docling's single-page parse
    output uses page_no=1; we need the real document page number.

    In-place mutation.
    """
    for pool_name in ("texts", "tables", "pictures", "groups"):
        for item in raw_json.get(pool_name) or []:
            prov_list = item.get("prov") or []
            for prov in prov_list:
                if isinstance(prov, dict):
                    prov["page_no"] = real_page_no

    # Re-key the single-page ``pages`` map. Docling numbers the lone page in a
    # single-page parse as "1"; rewrite the key to the real document page
    # number (and stamp page_no inside) so the merge below can union per-page
    # size metadata. image_crop / region re-parse read this map — without it
    # the crop fails with "page N metadata missing from parsed.json" and every
    # re-parse silently no-ops (applied=0, failed=1).
    pages = raw_json.get("pages")
    if isinstance(pages, dict) and pages:
        # Single-page parse → exactly one entry; take it regardless of key type.
        meta = next(iter(pages.values()))
        if isinstance(meta, dict):
            meta["page_no"] = real_page_no
        raw_json["pages"] = {str(real_page_no): meta}


# ─────────────────────────── merge / aggregate ──────────────────────────────


# Self-ref categories Docling uses. Order matters for renumbering
# consistency — keep this stable.
_REF_POOLS: tuple[str, ...] = ("texts", "tables", "pictures", "groups")


def _ref_target_pool(ref: str) -> str | None:
    """Given a self-ref like ``#/texts/4`` return ``texts``; otherwise None.

    Tolerates trailing/leading whitespace just in case (Docling shouldn't
    produce any, but raw_json comes from JSON dumps which can be reformatted).
    """
    if not isinstance(ref, str):
        return None
    s = ref.strip()
    if not s.startswith("#/"):
        return None
    rest = s[2:]
    if "/" not in rest:
        return None
    pool = rest.split("/", 1)[0]
    return pool if pool in _REF_POOLS else None


def _ref_index(ref: str) -> int | None:
    """Extract the integer index from ``#/texts/4`` → 4."""
    if not isinstance(ref, str):
        return None
    s = ref.strip()
    if not s.startswith("#/") or "/" not in s[2:]:
        return None
    parts = s.split("/")
    try:
        return int(parts[-1])
    except (ValueError, IndexError):
        return None


def _renumber_ref(ref: str, offsets: dict[str, int]) -> str:
    """Apply pool-specific offset to a self-ref. Returns original ref
    if pool unknown or index unparseable."""
    pool = _ref_target_pool(ref)
    idx = _ref_index(ref)
    if pool is None or idx is None:
        return ref
    offset = offsets.get(pool, 0)
    return f"#/{pool}/{idx + offset}"


def _renumber_refs_inplace(obj: Any, offsets: dict[str, int]) -> None:
    """Recursively walk dict/list and rewrite any string value that
    looks like a Docling self-ref using the given pool offsets.

    Touches:
      * ``self_ref`` keys (top-level on each pool item).
      * ``$ref`` keys (body.children entries, group.children, etc).
      * Any string fields whose value happens to look like ``#/pool/N``
        — we don't try to be selective; non-ref strings are left alone
        by ``_ref_target_pool`` returning None.

    In-place mutation; no return.
    """
    if isinstance(obj, dict):
        for key, val in obj.items():
            if isinstance(val, str) and val.startswith("#/"):
                obj[key] = _renumber_ref(val, offsets)
            else:
                _renumber_refs_inplace(val, offsets)
    elif isinstance(obj, list):
        for i, val in enumerate(obj):
            if isinstance(val, str) and val.startswith("#/"):
                obj[i] = _renumber_ref(val, offsets)
            else:
                _renumber_refs_inplace(val, offsets)


# ─────────────────────── checkpoint (per-page shards) ──────────────────────


def shard_path_for(processed_root: Path, page_no: int) -> Path:
    """Stable on-disk location for a single page's raw_json shard.

    Format: ``processed/{doc_id}/per_page/page_{NNNN}.json`` with
    zero-padded 4-digit page number so file listings sort naturally
    even for 1000+ page textbooks.
    """
    return processed_root / "per_page" / f"page_{page_no:04d}.json"


def write_page_shard(
    processed_root: Path,
    page_no: int,
    raw_json: dict[str, Any],
) -> None:
    """Persist one page's raw_json shard to disk.

    Used by parse_pdf to checkpoint progress incrementally. If the worker
    crashes mid-document, the next run reads existing shards and skips
    those pages entirely (see ``parse_pdf_per_page(skip_pages=...)``).

    Idempotent: silently overwrites an existing shard. Atomic via
    write-temp + rename so a partial write never corrupts state.
    """
    shard_dir = processed_root / "per_page"
    shard_dir.mkdir(parents=True, exist_ok=True)
    final = shard_path_for(processed_root, page_no)
    tmp = final.with_suffix(".tmp")
    # ensure_ascii=False — UA / RU content stays readable in shard for debug.
    tmp.write_text(json.dumps(raw_json, ensure_ascii=False), encoding="utf-8")
    tmp.replace(final)  # atomic rename


def list_existing_shards(processed_root: Path) -> dict[int, Path]:
    """Scan ``processed/{doc_id}/per_page/`` and return ``{page_no: path}``
    for every shard already on disk. parse_pdf uses this on start to
    build the resume ``skip_pages`` set + load existing raw_jsons.
    """
    shard_dir = processed_root / "per_page"
    if not shard_dir.exists():
        return {}
    out: dict[int, Path] = {}
    for f in shard_dir.glob("page_*.json"):
        stem = f.stem  # "page_0042"
        try:
            page_no = int(stem.split("_", 1)[1])
        except (IndexError, ValueError):
            continue
        out[page_no] = f
    return out


def load_page_shard(shard_path: Path) -> dict[str, Any]:
    """Read one shard back into memory. Validates basic shape."""
    raw = json.loads(shard_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Shard {shard_path} not a JSON object")
    return raw


def cleanup_shards(processed_root: Path) -> int:
    """Delete the per-page shard directory after a successful final
    parsed.json write. Returns count of files deleted.

    Called at parse_pdf success. Failure path leaves shards intact so
    a retry can resume. parsed.json on disk supersedes shards.
    """
    shard_dir = processed_root / "per_page"
    if not shard_dir.exists():
        return 0
    deleted = 0
    for f in shard_dir.glob("*.json"):
        f.unlink(missing_ok=True)
        deleted += 1
    # Drop the empty dir to keep processed/{id}/ tidy.
    try:
        shard_dir.rmdir()
    except OSError:
        pass  # not empty / permission — non-fatal
    return deleted


def merge_per_page_raw_json(per_page_raw: list[dict[str, Any]]) -> dict[str, Any]:
    """Combine N single-page Docling outputs into one document-wide raw_json.

    Args:
      per_page_raw: list of single-page ``raw_json`` dicts in **document
        order**. Each must have keys ``body``, ``texts``, ``tables``,
        ``pictures``, ``groups`` (any missing → treated as empty list).

    Returns the merged ``raw_json`` with:
      * ``body.children`` = concatenation of each page's body.children
        with $refs re-numbered globally.
      * ``texts``, ``tables``, ``pictures``, ``groups`` = concatenation
        of each page's pool, with each item's ``self_ref`` re-numbered
        globally and any internal $ref pointers (captions, group.children,
        vlm_description, etc) re-mapped accordingly.

    Correctness invariant (validated by tests): after merge, every $ref
    in ``body.children`` resolves to a unique item in one of the pools,
    and every item's ``self_ref`` is unique across the whole document.
    """
    merged: dict[str, Any] = {
        "body": {"children": []},
        "texts": [],
        "tables": [],
        "pictures": [],
        "groups": [],
        # Per-page size metadata, re-keyed to real page numbers by
        # ``_rewrite_prov_page_no``. Consumed by image_crop / region re-parse.
        "pages": {},
    }

    # Running offsets per pool, applied to the NEXT page's refs.
    offsets: dict[str, int] = {p: 0 for p in _REF_POOLS}

    for page_raw in per_page_raw:
        if not isinstance(page_raw, dict):
            continue

        # Take a defensive shallow copy of pool arrays so we don't
        # mutate the caller's data. The renumber walker mutates dicts
        # inside, so deepcopy each item.
        import copy as _copy
        page_copy = _copy.deepcopy(page_raw)

        # Apply current offsets to all refs INSIDE this page's data.
        _renumber_refs_inplace(page_copy, offsets)

        # Append pool items.
        for pool in _REF_POOLS:
            items = page_copy.get(pool) or []
            merged[pool].extend(items)

        # Append body.children entries (already renumbered above).
        page_body = page_copy.get("body") or {}
        page_children = page_body.get("children") or []
        merged["body"]["children"].extend(page_children)

        # Union per-page size metadata. Each shard carries a single
        # ``{str(real_page_no): {...size...}}`` entry (see
        # ``_rewrite_prov_page_no``); keys never collide across pages.
        page_pages = page_copy.get("pages")
        if isinstance(page_pages, dict):
            merged["pages"].update(page_pages)

        # Update offsets for the NEXT page using ORIGINAL pre-renumber
        # counts (length of the pool arrays we just appended).
        for pool in _REF_POOLS:
            offsets[pool] += len(page_raw.get(pool) or [])

    return merged
