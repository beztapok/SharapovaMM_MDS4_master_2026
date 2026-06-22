"""Phase 1 UX-polish FR-UX12/FR-UX13 — parse progress + reconcile schemas.

The progress endpoint returns a frozen snapshot of where ``parse_pdf``
is, plus a derived ``seconds_since_heartbeat`` to make the stale-detection
trivial on the frontend (no clock-skew math required).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


# Celery task states we surface. ``null`` means we don't know
# (task_id missing OR Redis result-backend dropped it).
CeleryTaskState = Literal[
    "PENDING", "RECEIVED", "STARTED", "PROGRESS", "SUCCESS",
    "FAILURE", "REVOKED", "RETRY",
]


class ParseProgressResponse(BaseModel):
    """Live snapshot of a document's parsing progress (FR-UX12)."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    status: str  # ProcessingStatus enum from the document
    current: int | None = Field(
        default=None,
        description="Last page number reported by the heartbeat. None pre-heartbeat.",
    )
    total: int | None = Field(
        default=None,
        description="Page count detected by Docling. None until first heartbeat.",
    )
    percent: int | None = Field(
        default=None,
        description="Current/total in 0-100. Convenience field.",
    )
    last_heartbeat_at: datetime | None = Field(
        default=None,
        description="When the worker last wrote parse_progress. None if never.",
    )
    seconds_since_heartbeat: float | None = Field(
        default=None,
        description=(
            "Server clock — last_heartbeat_at. None when no heartbeat. "
            "Frontend uses this directly to render stale banner."
        ),
    )
    celery_task_id: str | None = None
    celery_task_state: CeleryTaskState | None = None
    is_stuck: bool = Field(
        default=False,
        description=(
            "True when status='parsing' AND no heartbeat for > 30 min "
            "AND no active Celery task — UI shows reconcile CTA."
        ),
    )


class ReconcileResponse(BaseModel):
    """Result of a successful ``POST /reconcile-parsing``."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    previous_status: str
    new_status: Literal["failed"]
    reason: str
