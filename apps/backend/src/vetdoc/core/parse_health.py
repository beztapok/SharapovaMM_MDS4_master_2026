"""Phase 1 UX-polish §12 — shared parse-health helpers.

Single source of truth for the staleness rule that decides whether a
``documents.status='parsing'`` row should be flagged as **stuck**.

Two callers consume this:

  1. ``DocumentRead.is_stuck`` computed field (schemas/document.py) —
     used by the documents list view to render a red indicator on each
     row without an extra request per document. Fast, derives from
     ``status`` + ``updated_at`` only.

  2. ``api/documents.reconcile_parsing`` — adds a Celery
     ``inspect.active`` check on top of this predicate to make the
     definitive decision before flipping ``status='failed'``. The
     staleness predicate is the **necessary** condition; the inspect
     check is the **sufficient** condition.

The constants live here so both callers agree on the same threshold —
without this, a list-view "stuck" indicator could disagree with the
reconcile endpoint's verdict, confusing the curator.
"""

from __future__ import annotations

from datetime import datetime, timezone


# A ``documents.status='parsing'`` row whose heartbeat (``updated_at``)
# is older than this is considered stuck (FR-UX13). Chosen longer than
# the slowest single-page Docling step (OCR + layout on a complex page
# may take ~2 min), short enough that the curator sees the badge within
# one working session.
STALE_PARSE_MINUTES: int = 30


def is_parse_stuck(
    status: str,
    updated_at: datetime,
    *,
    now: datetime | None = None,
) -> bool:
    """Return True iff a document looks stuck in parsing.

    Args:
      status: current ``documents.status`` value.
      updated_at: ``documents.updated_at`` (timezone-aware). When the
        per-page heartbeat fires it touches this column; a row whose
        heartbeat hasn't fired for ``STALE_PARSE_MINUTES`` minutes is
        very likely the result of a SIGKILL'd worker (FR-UX12 fix
        couldn't write a final heartbeat).
      now: optional injected clock for tests; defaults to UTC ``now()``.

    Returns:
      True iff status is exactly ``"parsing"`` AND elapsed seconds since
      ``updated_at`` > ``STALE_PARSE_MINUTES`` × 60.

      Returns False for any terminal status (parsed / failed / pushed /
      etc) regardless of how old the row is — those are not "stuck",
      they're done.

      Returns False for fresh parsing (heartbeat under threshold) —
      worker is actively making progress.
    """
    if status != "parsing":
        return False
    if updated_at.tzinfo is None:
        # Defensive: treat naive as UTC. ORM ``DateTime(timezone=True)``
        # always returns aware, but other callers may pass naive.
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    clock = now or datetime.now(timezone.utc)
    elapsed_seconds = (clock - updated_at).total_seconds()
    return elapsed_seconds > STALE_PARSE_MINUTES * 60
