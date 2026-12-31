"""Strategy schedules: which strategy runs on which symbol after each daily refresh.

Revision ID: 20261231_0022
Revises: 20261230_0021
Create Date: 2026-12-31 00:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "20261231_0022"
down_revision = "20261230_0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "strategy_schedules",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("strategy_id", sa.String(length=64), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("stop_loss_fraction", sa.Float(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("symbol", "strategy_id", name="uq_strategy_schedules_symbol_strategy"),
    )


def downgrade() -> None:
    op.drop_table("strategy_schedules")
