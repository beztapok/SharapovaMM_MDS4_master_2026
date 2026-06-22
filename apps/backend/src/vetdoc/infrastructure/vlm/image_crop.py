"""Crop a single picture element out of the rendered page PNG.

We reuse the page PNGs already produced by pdftoppm (at 110 DPI per
`page_renderer.py`) — no need to re-open the PDF. The bbox from Docling's
prov[0] is in PDF points with `BOTTOMLEFT` origin; convert by:
  - x_left  = bbox.l * (png_height / pdf_height_pt)
  - x_right = bbox.r * scale
  - y_top   = (pdf_height_pt - bbox.t) * scale
  - y_bot   = (pdf_height_pt - bbox.b) * scale

This module is import-light (PIL only) and has no network dependencies, so
it's safe to import at task module top level.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from PIL import Image

logger = logging.getLogger(__name__)


class CropError(RuntimeError):
    """Picture not found / bbox missing / PNG absent."""


def load_parsed_json(processed_dir: str | Path, document_id: str) -> dict:
    """Read processed/{doc_id}/parsed.json with a containment check.

    Refuses to follow symlinks or escape processed_dir (OWASP A01).
    """
    root = Path(processed_dir).resolve()
    target = (root / document_id / "parsed.json").resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise CropError(f"path escapes processed_dir: {target}") from exc
    if not target.exists():
        raise CropError(f"parsed.json not found: {target}")
    return json.loads(target.read_text(encoding="utf-8"))


def find_picture(parsed: dict, picture_index: int) -> dict:
    """Return pictures[i] or raise."""
    pics = parsed.get("pictures") or []
    if not 0 <= picture_index < len(pics):
        raise CropError(
            f"picture_index {picture_index} out of range "
            f"(document has {len(pics)} pictures)"
        )
    return pics[picture_index]


def crop_picture(
    parsed: dict,
    picture: dict,
    processed_dir: str | Path,
    document_id: str,
) -> Image.Image:
    """Return the cropped PNG region for a picture element.

    Cropping uses the actual PNG/pt scale (PNG height / page height in pt),
    not the assumed DPI, so it stays correct if `page_renderer.py` ever
    changes the rendering resolution.
    """
    prov = (picture.get("prov") or [{}])[0]
    bbox = prov.get("bbox") or {}
    if not all(k in bbox for k in ("l", "t", "r", "b")):
        raise CropError(f"picture has no usable bbox: {prov!r}")

    page_no = prov.get("page_no")
    if not isinstance(page_no, int):
        raise CropError(f"picture has no page_no: {prov!r}")

    pages = parsed.get("pages") or {}
    page_meta = pages.get(str(page_no)) or pages.get(page_no)
    if not page_meta:
        raise CropError(f"page {page_no} metadata missing from parsed.json")
    page_h_pt = float(page_meta.get("size", {}).get("height") or 0)
    if page_h_pt <= 0:
        raise CropError(f"page {page_no} has invalid height: {page_h_pt}")

    # Resolve PNG path with containment check.
    root = Path(processed_dir).resolve()
    png_path = (root / document_id / "pages" / f"page-{page_no:04d}.png").resolve()
    try:
        png_path.relative_to(root)
    except ValueError as exc:
        raise CropError(f"path escapes processed_dir: {png_path}") from exc
    if not png_path.exists():
        raise CropError(f"page PNG not rendered yet: {png_path.name}")

    img = Image.open(png_path)
    W, H = img.size
    scale = H / page_h_pt

    # BOTTOMLEFT → PIL TOPLEFT.
    left   = max(0, int(bbox["l"] * scale))
    right  = min(W, int(bbox["r"] * scale))
    top    = max(0, int((page_h_pt - bbox["t"]) * scale))
    bottom = min(H, int((page_h_pt - bbox["b"]) * scale))

    if right <= left or bottom <= top:
        raise CropError(
            f"degenerate bbox after scale: ({left},{top},{right},{bottom})"
        )

    crop = img.crop((left, top, right, bottom))
    logger.debug(
        "vlm crop: doc=%s pic=%s page=%s bbox_pt=(%.1f,%.1f,%.1f,%.1f) "
        "→ px=(%d,%d,%d,%d) size=%s",
        document_id, picture.get("self_ref"), page_no,
        bbox["l"], bbox["t"], bbox["r"], bbox["b"],
        left, top, right, bottom, crop.size,
    )
    return crop


def crop_bbox(
    processed_dir: str | Path,
    document_id: str,
    page_no: int,
    bbox: dict[str, float],
    *,
    page_height_pt: float | None = None,
) -> Image.Image:
    """Crop an arbitrary bbox out of the cached page PNG.

    Used by the region re-parse endpoint AND the /crop preview endpoint.
    `bbox` is in PDF points, BOTTOMLEFT origin (l/t/r/b).
    `page_height_pt` lets the caller skip the parsed.json lookup; if None,
    we read parsed.json.
    """
    root = Path(processed_dir).resolve()
    png_path = (root / document_id / "pages" / f"page-{page_no:04d}.png").resolve()
    try:
        png_path.relative_to(root)
    except ValueError as exc:
        raise CropError(f"path escapes processed_dir: {png_path}") from exc
    if not png_path.exists():
        raise CropError(f"page PNG not rendered: {png_path.name}")

    if page_height_pt is None:
        parsed = load_parsed_json(processed_dir, document_id)
        pages = parsed.get("pages") or {}
        meta = pages.get(str(page_no)) or pages.get(page_no)
        if not meta:
            raise CropError(f"page {page_no} metadata missing from parsed.json")
        page_height_pt = float(meta.get("size", {}).get("height") or 0)
    if page_height_pt <= 0:
        raise CropError(f"page {page_no} has invalid height: {page_height_pt}")

    for key in ("l", "t", "r", "b"):
        if key not in bbox:
            raise CropError(f"bbox missing key {key!r}")

    img = Image.open(png_path)
    W, H = img.size
    scale = H / page_height_pt
    left   = max(0, int(bbox["l"] * scale))
    right  = min(W, int(bbox["r"] * scale))
    top    = max(0, int((page_height_pt - bbox["t"]) * scale))
    bottom = min(H, int((page_height_pt - bbox["b"]) * scale))

    if right <= left or bottom <= top:
        raise CropError(
            f"degenerate bbox: pt={bbox} → px=({left},{top},{right},{bottom})"
        )
    return img.crop((left, top, right, bottom))


def picture_classification(picture: dict) -> str | None:
    """Extract the top Docling PictureClassificationLabel if present.

    Returns the class_name string or None when no annotation exists.
    """
    for ann in picture.get("annotations") or []:
        if ann.get("kind") != "classification":
            continue
        preds = ann.get("predicted_classes") or []
        if preds:
            top = preds[0]
            return top.get("class_name")
    return None


__all__ = [
    "CropError",
    "crop_bbox",
    "crop_picture",
    "find_picture",
    "load_parsed_json",
    "picture_classification",
]
