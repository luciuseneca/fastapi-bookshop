"""Record actual impressions of all book recommendations.

Revision ID: 7e42e9b33b55
Revises: 66197ac0cea1
"""

import sqlalchemy as sa
from alembic import op


revision = "7e42e9b33b55"
down_revision = "66197ac0cea1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "book_recommendation_impressions",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("book_id", sa.Integer(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("shown_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "session_id", "book_id"),
    )
    op.create_index(
        "ix_book_rec_impressions_user_shown_at", "book_recommendation_impressions", ["user_id", "shown_at"],
    )
    op.create_index(
        op.f("ix_book_recommendation_impressions_book_id"), "book_recommendation_impressions", ["book_id"],
    )


def downgrade() -> None:
    op.drop_table("book_recommendation_impressions")
