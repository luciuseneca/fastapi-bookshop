"""Track checkout expiration, reconciliation leases and payment reviews.

Revision ID: 5ff36ad70ae1
Revises: c8e51a6d4b20
"""

import sqlalchemy as sa
from alembic import op


revision = "5ff36ad70ae1"
down_revision = "c8e51a6d4b20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("stripe_checkout_expires_at", sa.DateTime(timezone=True)))
    op.add_column("payments", sa.Column("stripe_reconciliation_next_at", sa.DateTime(timezone=True)))
    op.add_column("payments", sa.Column("stripe_reconciliation_lease_until", sa.DateTime(timezone=True)))
    op.add_column("payments", sa.Column("stripe_reconciliation_token", sa.Uuid()))
    # Existing payments start at attempt zero. Stripe provides the actual expiry on first lookup.
    op.add_column("payments", sa.Column("stripe_reconciliation_attempts", sa.Integer(), nullable=False,
                                        server_default="0"))
    op.create_table(
        "stripe_payment_reviews",
        sa.Column("event_id", sa.String(255), sa.ForeignKey("stripe_webhook_events.event_id"), primary_key=True),
        sa.Column("payment_intent_id", sa.String(255)),
        sa.Column("charge_id", sa.String(255)),
        sa.Column("object_id", sa.String(255), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("provider_status", sa.String(80), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("event_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )


def downgrade() -> None:
    op.drop_table("stripe_payment_reviews")
    op.drop_column("payments", "stripe_reconciliation_attempts")
    op.drop_column("payments", "stripe_reconciliation_token")
    op.drop_column("payments", "stripe_reconciliation_lease_until")
    op.drop_column("payments", "stripe_reconciliation_next_at")
    op.drop_column("payments", "stripe_checkout_expires_at")
