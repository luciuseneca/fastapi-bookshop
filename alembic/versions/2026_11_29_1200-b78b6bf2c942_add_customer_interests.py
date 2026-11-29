"""Add customer interests.

Revision ID: b78b6bf2c942
Revises: 7b6f4e2d9a31
"""

import sqlalchemy as sa
from alembic import op


revision = "b78b6bf2c942"
down_revision = "7b6f4e2d9a31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "interests_onboarding_pending",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_table(
        "customer_interests",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["category_id"], ["book_categories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "category_id"),
    )
    op.create_index(
        "ix_customer_interests_category_id",
        "customer_interests",
        ["category_id"],
    )


def downgrade() -> None:
    op.drop_table("customer_interests")
    op.drop_column("users", "interests_onboarding_pending")
