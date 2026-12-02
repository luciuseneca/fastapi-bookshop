"""Persist the source cart line and its version at checkout.

Revision ID: 68fc9b14a2e3
Revises: 8c0d7e4f21b6
"""

import sqlalchemy as sa
from alembic import op


revision = "68fc9b14a2e3"
down_revision = "8c0d7e4f21b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A constant initial version backfills existing rows without rewriting the table.
    # The snapshot also includes the line's primary key.
    op.add_column(
        "cart_items",
        sa.Column(
            "version",
            sa.Uuid(),
            nullable=False,
            server_default=sa.text("'00000000-0000-0000-0000-000000000000'::uuid"),
        ),
    )
    op.alter_column("cart_items", "version", server_default=sa.func.gen_random_uuid())
    op.add_column("order_items", sa.Column("source_cart_item_id", sa.Integer()))
    op.add_column("order_items", sa.Column("source_cart_item_version", sa.Uuid()))
    op.create_check_constraint(
        "ck_order_items_source_cart",
        "order_items",
        "(source_cart_item_id IS NULL) = (source_cart_item_version IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_order_items_source_cart", "order_items", type_="check")
    op.drop_column("order_items", "source_cart_item_version")
    op.drop_column("order_items", "source_cart_item_id")
    op.drop_column("cart_items", "version")
