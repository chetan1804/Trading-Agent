"""Separate a buy's stop-loss from a STOP order's trigger, and persist reduce_only.

Before this revision, a MARKET or LIMIT buy stored its stop-loss in stop_price.
Those values move to stop_loss_price; stop_price is now only a STOP order's trigger.

Revision ID: 20261218_0017
Revises: 20261217_0016
Create Date: 2026-12-18 00:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "20261218_0017"
down_revision = "20261217_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("paper_orders", sa.Column("stop_loss_price", sa.Float(), nullable=True))
    op.add_column(
        "paper_orders",
        sa.Column("reduce_only", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute(
        """
        UPDATE paper_orders
        SET stop_loss_price = CASE WHEN side = 'BUY' THEN stop_price END,
            stop_price = NULL
        WHERE order_type <> 'STOP' AND stop_price IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE paper_orders
        SET stop_price = stop_loss_price
        WHERE order_type <> 'STOP' AND stop_loss_price IS NOT NULL
        """
    )
    op.drop_column("paper_orders", "reduce_only")
    op.drop_column("paper_orders", "stop_loss_price")
