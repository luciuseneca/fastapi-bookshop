"""index support message pages

Revision ID: 3c45ed4b09da
Revises: f2b63da96a71
"""

from alembic import op


revision = "3c45ed4b09da"
down_revision = "f2b63da96a71"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_chat_messages_chat_id_id", "chat_messages", ["chat_id", "id"])
    op.drop_index("ix_chat_messages_chat_id", table_name="chat_messages")


def downgrade() -> None:
    op.create_index("ix_chat_messages_chat_id", "chat_messages", ["chat_id"])
    op.drop_index("ix_chat_messages_chat_id_id", table_name="chat_messages")
