"""Track payment dates and distinguish verified daily sales.

Revision ID: 95ecd7b26af3
Revises: d4a9c8f2e731
"""

import sqlalchemy as sa
from alembic import op


revision = "95ecd7b26af3"
down_revision = "d4a9c8f2e731"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Точная дата оплаты старых заказов не сохранялась.
    op.add_column("payments", sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f("ix_payments_paid_at"), "payments", ["paid_at"])
    op.add_column(
        "book_popularity_stats",
        sa.Column("sales_by_payment_date", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("book_popularity_stats", "sales_by_payment_date")
    op.drop_index(op.f("ix_payments_paid_at"), table_name="payments")
    op.drop_column("payments", "paid_at")
