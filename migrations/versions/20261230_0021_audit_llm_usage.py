"""Record LLM use on audit log entries: details, and the estimated cost to sum for the daily cap.

Revision ID: 20261230_0021
Revises: 20261225_0020
Create Date: 2026-12-30 00:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "20261230_0021"
down_revision = "20261225_0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("audit_logs", sa.Column("details", sa.JSON(), nullable=True))
    op.add_column("audit_logs", sa.Column("llm_cost_usd", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("audit_logs", "llm_cost_usd")
    op.drop_column("audit_logs", "details")
