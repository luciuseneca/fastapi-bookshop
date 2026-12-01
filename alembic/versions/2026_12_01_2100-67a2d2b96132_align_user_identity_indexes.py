"""Align email lookup and OAuth identity with their unique indexes.

Revision ID: 67a2d2b96132
Revises: 54d8e927ac13
"""

import sqlalchemy as sa
from alembic import op


revision = "67a2d2b96132"
down_revision = "54d8e927ac13"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM users GROUP BY lower(email) HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION 'Duplicate case-insensitive user emails must be resolved before upgrading';
            END IF;
        END
        $$;
    """)
    op.create_index("ix_users_email_lower", "users", [sa.text("lower(email)")], unique=True)
    op.create_index(
        "ix_users_oauth_provider_oauth_id", "users", ["oauth_provider", "oauth_id"], unique=True,
    )
    op.drop_index("ix_users_email", table_name="users")
    op.drop_index("ix_users_oauth_id", table_name="users")


def downgrade() -> None:
    op.execute("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM users WHERE oauth_id IS NOT NULL GROUP BY oauth_id HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION 'Duplicate user OAuth IDs must be resolved before downgrading';
            END IF;
        END
        $$;
    """)
    op.create_index("ix_users_oauth_id", "users", ["oauth_id"], unique=True)
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.drop_index("ix_users_oauth_provider_oauth_id", table_name="users")
    op.drop_index("ix_users_email_lower", table_name="users")
