"""Track actual impressions of book exploration recommendations.

Revision ID: 66197ac0cea1
Revises: 95ecd7b26af3
"""

import sqlalchemy as sa
from alembic import op


revision = "66197ac0cea1"
down_revision = "95ecd7b26af3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "book_exploration_impressions",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("book_id", sa.Integer(), nullable=False),
        sa.Column("variant", sa.String(10), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("shown_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "session_id", "book_id"),
    )
    op.create_index(
        "ix_book_exploration_impressions_shown_at", "book_exploration_impressions", ["shown_at"],
    )
    op.create_index(
        op.f("ix_book_exploration_impressions_book_id"), "book_exploration_impressions", ["book_id"],
    )


def downgrade() -> None:
    op.drop_table("book_exploration_impressions")
