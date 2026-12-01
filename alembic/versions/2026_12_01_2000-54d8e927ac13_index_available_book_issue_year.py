"""Index available books by publication year.

Revision ID: 54d8e927ac13
Revises: 7e42e9b33b55
"""

import sqlalchemy as sa
from alembic import op


revision = "54d8e927ac13"
down_revision = "7e42e9b33b55"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_books_available_issue_year_id",
            "books",
            [sa.text("issue_year DESC NULLS LAST"), "id"],
            postgresql_where=sa.text("is_available IS TRUE"),
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_books_available_issue_year_id",
            table_name="books",
            postgresql_concurrently=True,
        )
