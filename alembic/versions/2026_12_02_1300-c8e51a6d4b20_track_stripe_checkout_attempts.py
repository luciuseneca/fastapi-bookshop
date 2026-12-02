"""Track Stripe Checkout attempts and webhook processing outcomes.

Revision ID: c8e51a6d4b20
Revises: e13c0e42fae5
"""

import sqlalchemy as sa
from alembic import op


revision = "c8e51a6d4b20"
down_revision = "e13c0e42fae5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("stripe_checkout_attempt_id", sa.String(36), nullable=True))
    op.add_column("payments", sa.Column("stripe_checkout_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("payments", sa.Column("stripe_checkout_rejected_at", sa.DateTime(timezone=True), nullable=True))
    op.create_unique_constraint(
        "uq_payments_stripe_checkout_attempt_id", "payments", ["stripe_checkout_attempt_id"],
    )
    op.create_table(
        "stripe_webhook_events",
        sa.Column("event_id", sa.String(255), primary_key=True),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("session_id", sa.String(255), nullable=True),
        sa.Column("outcome", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("stripe_webhook_events")
    op.drop_constraint("uq_payments_stripe_checkout_attempt_id", "payments", type_="unique")
    op.drop_column("payments", "stripe_checkout_rejected_at")
    op.drop_column("payments", "stripe_checkout_started_at")
    op.drop_column("payments", "stripe_checkout_attempt_id")
