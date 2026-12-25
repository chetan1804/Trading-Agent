"""Record where each stored bar came from and when it was stored.

Existing bars were all posted to /api/market-data/ingest, so they get source
"ingest"; their stored_at is the migration time.

Revision ID: 20261225_0020
Revises: 20261219_0019
Create Date: 2026-12-25 00:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "20261225_0020"
down_revision = "20261219_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "market_data",
        sa.Column("source", sa.String(length=16), nullable=False, server_default="ingest"),
    )
    op.add_column(
        "market_data",
        sa.Column(
            "stored_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )


def downgrade() -> None:
    op.drop_column("market_data", "stored_at")
    op.drop_column("market_data", "source")
