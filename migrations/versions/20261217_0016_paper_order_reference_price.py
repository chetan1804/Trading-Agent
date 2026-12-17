"""Persist the risk-approved reference price for paper orders.

Revision ID: 20261217_0016
Revises: 20261114_0015
Create Date: 2026-12-17 00:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "20261217_0016"
down_revision = "20261114_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("paper_orders", sa.Column("reference_price", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("paper_orders", "reference_price")
