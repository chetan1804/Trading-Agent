"""Take-profit: an optional fraction on strategy schedules and a price on paper orders.

Revision ID: 20270101_0023
Revises: 20261231_0022
Create Date: 2027-01-01 00:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "20270101_0023"
down_revision = "20261231_0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("strategy_schedules", sa.Column("take_profit_fraction", sa.Float()))
    op.add_column("paper_orders", sa.Column("take_profit_price", sa.Float()))


def downgrade() -> None:
    op.drop_column("paper_orders", "take_profit_price")
    op.drop_column("strategy_schedules", "take_profit_fraction")
