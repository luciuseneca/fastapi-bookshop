"""Separate account verification from deactivation.

Revision ID: d4a9c8f2e731
Revises: 1c9a2e6c38ed
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "d4a9c8f2e731"
down_revision = "1c9a2e6c38ed"
branch_labels = None
depends_on = None

user_status = postgresql.ENUM(
    "pending_verification",
    "active",
    "disabled",
    name="user_status_enum",
    create_type=False,
)


def upgrade() -> None:
    user_status.create(op.get_bind())
    op.add_column("users", sa.Column("status", user_status, nullable=True))
    # Legacy false values do not distinguish unverified accounts from disabled ones.
    op.execute("""
        UPDATE users
        SET status = (
            CASE WHEN is_active THEN 'active' ELSE 'disabled' END
        )::user_status_enum
    """)
    op.alter_column("users", "status", nullable=False)
    op.drop_column("users", "is_active")


def downgrade() -> None:
    op.add_column("users", sa.Column("is_active", sa.Boolean(), nullable=True))
    op.execute("UPDATE users SET is_active = (status = 'active')")
    op.alter_column("users", "is_active", nullable=False)
    op.drop_column("users", "status")
    user_status.drop(op.get_bind())
