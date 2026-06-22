"""Add geographic_distribution structured-content variants to chunks.content_type.

Real-data validation 2026-05-17 discovered yet another diagram class:
geographic distribution maps (Echinococcus prevalence by European country,
heartworm endemic areas, leishmaniasis zones, etc). Becomes the 8th kind.

Three new ENUM values:
  - structured_geographic_distribution_master   (one per map)
  - structured_geographic_distribution_variant  (one per strain summary)
  - structured_geographic_distribution_area     (one per country/region)

Revision ID: 0008_geographic_distribution_content_types
Revises: 0007_life_cycle_content_types
Create Date: 2026-05-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008_geo_dist_content_types"
down_revision: str | None = "0007_life_cycle_content_types"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_NEW_VALUES = [
    "structured_geographic_distribution_master",
    "structured_geographic_distribution_variant",
    "structured_geographic_distribution_area",
]


def upgrade() -> None:
    for v in _NEW_VALUES:
        op.execute(f"ALTER TYPE content_type ADD VALUE IF NOT EXISTS '{v}'")


def downgrade() -> None:
    # Same caveat as 0006/0007: Postgres can't DROP VALUE without recreating
    # the enum. No-op the downgrade to avoid orphaning rows.
    pass
