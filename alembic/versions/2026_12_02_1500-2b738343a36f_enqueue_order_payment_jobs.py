"""Store post-payment jobs and distinguish expired Checkout sessions.

Revision ID: 2b738343a36f
Revises: 5ff36ad70ae1
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "2b738343a36f"
down_revision = "5ff36ad70ae1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("stripe_checkout_expired", sa.Boolean()))
    op.create_table(
        "order_payment_jobs",
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cart_snapshot", JSONB()),
        sa.Column("events_saved", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_order_payment_jobs_available_at", "order_payment_jobs", ["available_at"])


def downgrade() -> None:
    op.drop_table("order_payment_jobs")
    op.drop_column("payments", "stripe_checkout_expired")
