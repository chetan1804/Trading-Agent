"""Store training feature standard deviations so drift can be measured in them.

Existing models get an empty mapping; monitoring reports their drift as
unavailable until they are retrained.

Revision ID: 20261219_0019
Revises: 20261218_0018
Create Date: 2026-12-19 00:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "20261219_0019"
down_revision = "20261218_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "registered_models",
        sa.Column("feature_baseline_std", sa.JSON(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("registered_models", "feature_baseline_std")
