"""Add life_cycle structured-content variants to chunks.content_type enum.

Real-data validation 2026-05-17 discovered the 6 kinds from
specs/phase-1-structured-content don't cover biological life cycles
(Toxocara canis, Echinococcus, etc) which are common in veterinary
parasitology textbooks. life_cycle becomes the 7th kind.

Three new ENUM values:
  - structured_life_cycle_master       (one per diagram)
  - structured_life_cycle_stage        (one per biological stage)
  - structured_life_cycle_transition   (one per arrow)
  - structured_life_cycle_zoonotic     (one if zoonotic=true)

Revision ID: 0007_life_cycle_content_types
Revises: 0006_structured_content_types
Create Date: 2026-05-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007_life_cycle_content_types"
down_revision: str | None = "0006_structured_content_types"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_NEW_VALUES = [
    "structured_life_cycle_master",
    "structured_life_cycle_stage",
    "structured_life_cycle_transition",
    "structured_life_cycle_zoonotic",
]


def upgrade() -> None:
    for v in _NEW_VALUES:
        op.execute(f"ALTER TYPE content_type ADD VALUE IF NOT EXISTS '{v}'")


def downgrade() -> None:
    # Same caveat as 0006: Postgres can't DROP VALUE without recreating the
    # enum. No-op the downgrade to avoid orphaning rows. Manual recovery
    # path documented in 0006_structured_content_types.py.
    pass
