"""Link a protective stop-loss order to the buy order whose fill created it.

Revision ID: 20261218_0018
Revises: 20261218_0017
Create Date: 2026-12-18 00:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "20261218_0018"
down_revision = "20261218_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("paper_orders", sa.Column("parent_order_id", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("paper_orders", "parent_order_id")
