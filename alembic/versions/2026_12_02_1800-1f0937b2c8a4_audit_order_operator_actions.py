"""Audit order fulfillment and acknowledgements of Stripe payment reviews.

Revision ID: 1f0937b2c8a4
Revises: 68fc9b14a2e3
"""

import sqlalchemy as sa
from alembic import op


revision = "1f0937b2c8a4"
down_revision = "68fc9b14a2e3"
branch_labels = None
depends_on = None

REVIEW_AUTHOR_FK = "fk_stripe_payment_reviews_reviewed_by_users"
REVIEW_AUDIT_CHECK = "ck_stripe_payment_reviews_audit"
FULFILLMENT_TABLE = "order_fulfillment_transitions"


def upgrade() -> None:
    op.create_table(
        FULFILLMENT_TABLE,
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("from_status", sa.String(20), nullable=False),
        sa.Column("to_status", sa.String(20), primary_key=True),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "(from_status = 'paid' AND to_status = 'shipped') OR "
            "(from_status = 'shipped' AND to_status = 'delivered')",
            name="ck_order_fulfillment_transitions_allowed_statuses",
        ),
        sa.CheckConstraint("btrim(reason) <> ''", name="ck_order_fulfillment_transitions_reason"),
    )
    op.create_index("ix_order_fulfillment_transitions_author_id", FULFILLMENT_TABLE, ["author_id"])

    # Legacy acknowledgements have no recorded reason.
    op.add_column("stripe_payment_reviews", sa.Column("reviewed_reason", sa.String(500)))
    op.create_check_constraint(
        REVIEW_AUDIT_CHECK,
        "stripe_payment_reviews",
        "reviewed_reason IS NULL OR "
        "(reviewed_at IS NOT NULL AND reviewed_by IS NOT NULL AND btrim(reviewed_reason) <> '')",
    )
    op.drop_constraint(REVIEW_AUTHOR_FK, "stripe_payment_reviews", type_="foreignkey")
    op.create_foreign_key(
        REVIEW_AUTHOR_FK, "stripe_payment_reviews", "users", ["reviewed_by"], ["id"], ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(REVIEW_AUTHOR_FK, "stripe_payment_reviews", type_="foreignkey")
    op.create_foreign_key(
        REVIEW_AUTHOR_FK, "stripe_payment_reviews", "users", ["reviewed_by"], ["id"], ondelete="SET NULL",
    )
    op.drop_constraint(REVIEW_AUDIT_CHECK, "stripe_payment_reviews", type_="check")
    op.drop_column("stripe_payment_reviews", "reviewed_reason")
    op.drop_table(FULFILLMENT_TABLE)
