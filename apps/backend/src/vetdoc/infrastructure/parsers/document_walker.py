"""Single source of truth for walking a Docling parsed.json in reading order.

Three downstream consumers need the same iteration: the Parse Review API
(builds the right pane), the chunker (`_load_parsed_document`), and the
worker classifier (`_classify_raw_json`). Keeping the walk logic in one
place means a fix here lands in all three.

What this module handles:

  1. body.children traversal — the canonical reading order.
  2. Group expansion — `groups[N]` (label="list") wraps list_items.
  3. Caption injection — table/picture captions live OUTSIDE body.children
     (Docling considers them "owned" by the parent), inject right before
     the parent.
  4. Orphan recovery — text/table/picture items that are NOT in body.children,
     NOT inside any group, and NOT consumed as a caption. Docling occasionally
     leaves prominent headings (e.g. a stylized section title with a coloured
     graphic background) as bare entries in the texts pool. We recover them by
     bbox-top insertion into the page sequence: each orphan slots in BEFORE
     the first body item that sits visually below it on the page.

Coord origin assumption: Docling currently uses BOTTOMLEFT, so a higher
`bbox.t` value means "higher on the page". This module uses `-bbox.t` as
the sort key so descending-by-y matches top-to-bottom reading order.
"""

from __future__ import annotations

import logging
from typing import Any, Iterator

logger = logging.getLogger(__name__)


def walk_pages(data: dict) -> dict[int, list[tuple[dict, str]]]:
    """Build a per-page ordered list of (item, kind) tuples.

    Returns dict keyed by 1-indexed page_no. Each list mixes items in
    reading order: body items, captions injected before tables/pictures,
    list items recovered from groups, and orphan items inserted by bbox.

    Side-effect-free; safe to call multiple times.
    """
    pools = {
        "texts": data.get("texts") or [],
        "tables": data.get("tables") or [],
        "pictures": data.get("pictures") or [],
        "groups": data.get("groups") or [],
    }

    # Collect refs that are "owned" by tables/pictures captions. These are
    # injected explicitly by the body walk, so they should NOT also count as
    # orphans even when not in body.children.
    consumed_caption_refs: set[str] = set()
    for col in ("tables", "pictures"):
        for item in pools[col]:
            for ref in item.get("captions") or []:
                r = (ref or {}).get("$ref")
                if r:
                    consumed_caption_refs.add(r)

    # Collect refs that live INSIDE a picture's `children` array. Docling's
    # layout analyzer sometimes wraps a table area in a "picture" container
    # AND extracts every cell as a standalone text item, listing those texts
    # in the picture's children. Without this exclusion, orphan recovery
    # fishes all 91 cell fragments back into the page as paragraph chunks —
    # duplicating the table content as a stream of single-word paragraphs.
    # See doc c8333f56 page 32: pictures/29 had 91 children, all already
    # represented inside tables/9.
    for pic in pools["pictures"]:
        for ref in pic.get("children") or []:
            r = (ref or {}).get("$ref")
            if r:
                consumed_caption_refs.add(r)

    body = data.get("body") or {}
    children = body.get("children") if isinstance(body, dict) else None

    # ── 1. Walk body.children, expanding groups + injecting captions. ────────
    body_seq: list[tuple[dict, str]] = []
    seen_refs: set[str] = set()
    seen_groups: set[int] = set()

    def walk(refs: list) -> None:
        for child in refs:
            ref = (child or {}).get("$ref", "")
            parts = ref.lstrip("#/").split("/")
            if len(parts) != 2:
                continue
            kind, idx_str = parts
            if kind not in pools:
                continue
            try:
                idx = int(idx_str)
            except ValueError:
                continue
            pool = pools[kind]
            if not (0 <= idx < len(pool)):
                continue
            item = pool[idx]

            if kind == "groups":
                gid = id(item)
                if gid in seen_groups:
                    continue
                seen_groups.add(gid)
                walk(item.get("children") or [])
                continue

            # Item was replaced by a reviewer region re-parse — skip it
            # entirely (not visible in side-by-side, not chunked, not even
            # eligible for orphan recovery). Keep the `seen_refs` mark so
            # the orphan pass doesn't try to re-introduce it.
            if item.get("reviewer_replaced_by"):
                self_ref = item.get("self_ref")
                if self_ref:
                    seen_refs.add(self_ref)
                continue

            # Inject caption(s) right before tables/pictures.
            if kind in ("tables", "pictures"):
                for cap_ref in item.get("captions") or []:
                    cap = _resolve(cap_ref, pools)
                    if cap is not None:
                        cap_kind = (cap_ref or {}).get("$ref", "").lstrip("#/").split("/")[0]
                        body_seq.append((cap, cap_kind))
                        cap_self = cap.get("self_ref")
                        if cap_self:
                            seen_refs.add(cap_self)

            body_seq.append((item, kind))
            self_ref = item.get("self_ref")
            if self_ref:
                seen_refs.add(self_ref)

    if children:
        walk(children)
    else:
        # Fallback: no body.children — flat order.
        for kind in ("texts", "tables", "pictures"):
            for item in pools[kind]:
                body_seq.append((item, kind))
                self_ref = item.get("self_ref")
                if self_ref:
                    seen_refs.add(self_ref)

    # ── 2. Identify orphans. ─────────────────────────────────────────────────
    orphans: list[tuple[dict, str]] = []
    for kind in ("texts", "tables", "pictures"):
        for idx, item in enumerate(pools[kind]):
            self_ref = item.get("self_ref", f"#/{kind}/{idx}")
            if self_ref in seen_refs:
                continue
            if self_ref in consumed_caption_refs:
                continue
            # Replaced-by-reparse items must never resurface as orphans either.
            if item.get("reviewer_replaced_by"):
                continue
            orphans.append((item, kind))

    if orphans:
        logger.info(
            "document_walker: recovered %d orphan items "
            "(top-of-page headings, etc.)", len(orphans),
        )

    # ── 3. Group everything by page, then merge orphans into each page by bbox. ─
    by_page: dict[int, list[tuple[dict, str]]] = {}
    for item, kind in body_seq:
        page = _page_of(item)
        if page is None:
            continue
        by_page.setdefault(page, []).append((item, kind))

    orphans_by_page: dict[int, list[tuple[dict, str]]] = {}
    for item, kind in orphans:
        page = _page_of(item)
        if page is None:
            continue
        orphans_by_page.setdefault(page, []).append((item, kind))

    for page, orphan_list in orphans_by_page.items():
        body_for_page = by_page.setdefault(page, [])
        by_page[page] = _insert_by_bbox(body_for_page, orphan_list)

    return by_page


def iter_in_order(data: dict) -> Iterator[tuple[dict, str]]:
    """Yield (item, kind) across the whole document in reading order.

    Convenience for callers that don't need per-page grouping. Pages are
    visited in ascending order; within a page, body order + orphan insertion.
    """
    pages = walk_pages(data)
    for page in sorted(pages.keys()):
        yield from pages[page]


# ─────────────────────────────────────────────────────────────────────────────


def _resolve(ref_dict: Any, pools: dict) -> dict | None:
    ref = (ref_dict or {}).get("$ref", "")
    parts = ref.lstrip("#/").split("/")
    if len(parts) != 2:
        return None
    kind, idx_str = parts
    try:
        idx = int(idx_str)
    except ValueError:
        return None
    pool = pools.get(kind, [])
    return pool[idx] if 0 <= idx < len(pool) else None


def _page_of(item: dict) -> int | None:
    prov = item.get("prov") or []
    if not prov:
        return None
    page_no = prov[0].get("page_no") or prov[0].get("page")
    return int(page_no) if page_no else None


def _bbox_top(item: dict) -> float | None:
    prov = item.get("prov") or []
    if not prov:
        return None
    bbox = prov[0].get("bbox") or {}
    t = bbox.get("t")
    if t is None:
        return None
    try:
        return float(t)
    except (TypeError, ValueError):
        return None


def _insert_by_bbox(
    body_seq: list[tuple[dict, str]],
    orphans: list[tuple[dict, str]],
) -> list[tuple[dict, str]]:
    """Insert each orphan into body_seq just BEFORE the first body item that
    visually sits below it (smaller bbox.t in BOTTOMLEFT origin).

    Orphans without bbox land at the end of the page sequence. Body items
    without bbox keep their relative position to other body items.
    """
    result = list(body_seq)
    # Sort orphans by bbox.t descending (top-of-page first) so insertions
    # accumulate naturally without re-walking.
    orphans_sorted = sorted(
        orphans, key=lambda x: -(_bbox_top(x[0]) or 0),
    )
    for orphan_item, orphan_kind in orphans_sorted:
        ot = _bbox_top(orphan_item)
        insert_at = len(result)
        if ot is not None:
            for i, (it, _k) in enumerate(result):
                bt = _bbox_top(it)
                if bt is None:
                    continue
                if bt < ot:
                    insert_at = i
                    break
        result.insert(insert_at, (orphan_item, orphan_kind))
    return result
