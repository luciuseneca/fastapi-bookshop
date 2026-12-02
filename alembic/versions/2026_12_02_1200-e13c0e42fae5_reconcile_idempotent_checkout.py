"""Persist checkout intents, payment currency and recovery data.

Revision ID: e13c0e42fae5
Revises: 67a2d2b96132
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "e13c0e42fae5"
down_revision = "67a2d2b96132"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("idempotency_key", sa.String(255), nullable=True))
    op.add_column("orders", sa.Column("request_fingerprint", sa.String(64), nullable=True))
    op.create_unique_constraint(
        "uq_orders_user_id_idempotency_key", "orders", ["user_id", "idempotency_key"],
    )
    op.add_column("payments", sa.Column("currency", sa.String(3), nullable=True))
    op.add_column("payments", sa.Column("stripe_checkout_request", postgresql.JSONB(), nullable=True))
    op.add_column("payments", sa.Column("stripe_checkout_url", sa.Text(), nullable=True))
    op.execute("ALTER TYPE order_status_enum ADD VALUE 'refund_required'")


def downgrade() -> None:
    # The cast fails and rolls back if any order still requires a refund.
    op.execute("ALTER TYPE order_status_enum RENAME TO order_status_enum_new")
    op.execute("CREATE TYPE order_status_enum AS ENUM ('pending', 'paid', 'shipped', 'delivered', 'canceled')")
    op.execute("ALTER TABLE orders ALTER COLUMN status TYPE order_status_enum USING status::text::order_status_enum")
    op.execute("DROP TYPE order_status_enum_new")
    op.drop_column("payments", "stripe_checkout_url")
    op.drop_column("payments", "stripe_checkout_request")
    op.drop_column("payments", "currency")
    op.drop_constraint("uq_orders_user_id_idempotency_key", "orders", type_="unique")
    op.drop_column("orders", "request_fingerprint")
    op.drop_column("orders", "idempotency_key")
