"""Render PDF pages to PNG via pdftoppm.

Used by parse_pdf to produce processed/{doc_id}/pages/page-001.png ...
which the Parse Review UI shows side-by-side with the parsed Markdown.

OWASP A01/A03 — paths are derived from a UUID document_id and an integer
page number; we never accept a user-supplied path component for write OR
read. The Parse Review API endpoint that serves these images additionally
re-resolves the absolute path and checks containment in processed_dir.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

# pdftoppm zero-pads to a configurable digit count; we use 4 → page-0001.png
# (sufficient for any sane book length).
_PAGE_DIGITS = 4
_PAGE_FILENAME_RE = re.compile(rf"^page-(\d{{{_PAGE_DIGITS}}})\.png$")


def render_pages(
    pdf_path: str | Path,
    output_dir: str | Path,
    *,
    dpi: int = 110,
) -> list[Path]:
    """Run pdftoppm and return the list of generated PNG paths in page order.

    Output filenames: page-0001.png, page-0002.png, ...

    Raises FileNotFoundError if pdftoppm is missing or the PDF doesn't exist.
    Raises subprocess.CalledProcessError on render failure (caller should
    persist this to Document.error).
    """
    pdf_path = Path(pdf_path).resolve()
    output_dir = Path(output_dir).resolve()

    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    if shutil.which("pdftoppm") is None:
        raise FileNotFoundError(
            "pdftoppm not found in PATH (install poppler-utils in the image)"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = output_dir / "page"

    cmd = [
        "pdftoppm",
        "-png",
        "-r", str(dpi),
        f"-l", "999999",          # render all pages (default)
        f"-f", "1",
        # Pad page numbers to fixed width so lexical sort matches numeric sort.
        # pdftoppm 22+ supports this option; older versions just zero-pad to
        # match the highest page width. We pass it for determinism.
    ]
    # Only add -digits if pdftoppm supports it; older versions error out.
    if _pdftoppm_supports_digits():
        cmd += ["-digits", str(_PAGE_DIGITS)]
    cmd += [str(pdf_path), str(prefix)]

    logger.info("page_renderer: %s", " ".join(cmd))
    proc = subprocess.run(
        cmd, check=False, capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        logger.error(
            "pdftoppm failed (rc=%d): stderr=%s", proc.returncode, proc.stderr.strip(),
        )
        raise subprocess.CalledProcessError(
            proc.returncode, cmd, output=proc.stdout, stderr=proc.stderr,
        )

    # Normalize filenames to fixed-width zero-padded form regardless of pdftoppm
    # version (older poppler ignores `-digits`). Lets every consumer rely on a
    # single naming scheme without runtime branching.
    _normalize_page_filenames(output_dir)

    pages = sorted(output_dir.glob("page-*.png"))
    logger.info("page_renderer: %d PNGs produced in %s", len(pages), output_dir)
    return pages


def _normalize_page_filenames(output_dir: Path) -> None:
    """Rename page-N.png → page-NNNN.png so lookup is deterministic.

    Idempotent: already-padded files are left alone.
    """
    short_re = re.compile(r"^page-(\d+)\.png$")
    for p in output_dir.glob("page-*.png"):
        m = short_re.match(p.name)
        if not m:
            continue
        n = int(m.group(1))
        target = p.with_name(f"page-{n:0{_PAGE_DIGITS}d}.png")
        if p.name != target.name:
            p.rename(target)


def page_image_path(processed_dir: str | Path, document_id: str, page_number: int) -> Path:
    """Resolve the canonical PNG path for (document_id, page_number).

    Returned path is absolute and confirmed to live under processed_dir/{document_id}/pages.
    Raises ValueError on path-traversal attempts (page_number out of range).
    """
    if page_number < 1 or page_number > 999999:
        raise ValueError(f"page_number out of range: {page_number}")

    processed_root = Path(processed_dir).resolve()
    pages_dir = (processed_root / document_id / "pages").resolve()
    candidate = (pages_dir / f"page-{page_number:0{_PAGE_DIGITS}d}.png").resolve()

    # Containment check — defence in depth even though all components are
    # constructed from validated input above.
    try:
        candidate.relative_to(pages_dir)
    except ValueError as exc:
        raise ValueError(f"resolved path escapes pages_dir: {candidate}") from exc

    return candidate


# ── internal ───────────────────────────────────────────────────────────────

_DIGITS_SUPPORTED: bool | None = None


def _pdftoppm_supports_digits() -> bool:
    """pdftoppm before poppler 22.x didn't have -digits; degrade gracefully."""
    global _DIGITS_SUPPORTED
    if _DIGITS_SUPPORTED is not None:
        return _DIGITS_SUPPORTED
    try:
        proc = subprocess.run(
            ["pdftoppm", "-h"], check=False, capture_output=True, text=True, timeout=5,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        _DIGITS_SUPPORTED = "-digits" in out
    except Exception:
        _DIGITS_SUPPORTED = False
    return _DIGITS_SUPPORTED
