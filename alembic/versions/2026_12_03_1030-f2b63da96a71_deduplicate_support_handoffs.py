"""deduplicate support handoffs

Revision ID: f2b63da96a71
Revises: 5a3c8d70e291
"""

import sqlalchemy as sa
from alembic import op


revision = "f2b63da96a71"
down_revision = "5a3c8d70e291"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_messages", sa.Column("handoff_request_id", sa.Uuid(), nullable=True))
    op.create_index(
        "uq_chat_messages_handoff_request",
        "chat_messages",
        ["chat_id", "handoff_request_id"],
        unique=True,
        postgresql_where=sa.text("handoff_request_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_chat_messages_handoff_request", table_name="chat_messages")
    op.drop_column("chat_messages", "handoff_request_id")
