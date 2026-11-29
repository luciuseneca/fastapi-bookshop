"""Add book recommendation dismissals.

Revision ID: 1c9a2e6c38ed
Revises: b78b6bf2c942
"""

import sqlalchemy as sa
from alembic import op


revision = "1c9a2e6c38ed"
down_revision = "b78b6bf2c942"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "book_recommendation_dismissals",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("book_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "book_id"),
    )
    op.create_index(
        "ix_book_recommendation_dismissals_user_id_id",
        "book_recommendation_dismissals", ["user_id", "id"],
    )
    op.create_index(
        "ix_book_recommendation_dismissals_book_id",
        "book_recommendation_dismissals", ["book_id"],
    )


def downgrade() -> None:
    op.drop_table("book_recommendation_dismissals")
