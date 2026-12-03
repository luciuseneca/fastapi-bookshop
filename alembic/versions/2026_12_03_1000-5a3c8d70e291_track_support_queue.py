"""Track when support chats enter the human queue.

Revision ID: 5a3c8d70e291
Revises: 1f0937b2c8a4
"""

import sqlalchemy as sa
from alembic import op


revision = "5a3c8d70e291"
down_revision = "1f0937b2c8a4"
branch_labels = None
depends_on = None


QUEUE_INDEX = "ix_chat_escalation_queue"
QUEUE_FIELDS_CHECK = "chat_queue_fields_together"


def upgrade() -> None:
    op.add_column("chats", sa.Column("queued_at", sa.DateTime(timezone=True)))
    op.add_column("chats", sa.Column("queue_topic", sa.String(120)))
    op.add_column("chats", sa.Column("status_version", sa.Integer(), server_default="0", nullable=False))
    # Legacy chats have no transfer timestamp. Use the last recorded activity
    # for explicit escalations and chats already assigned to a manager.
    op.execute(
        """
        UPDATE chats
        SET queued_at = last_message_at,
            queue_topic = CASE escalation_reason
                WHEN 'operator_request' THEN 'Запрос оператора'
                WHEN 'complex_case' THEN 'Сложный вопрос'
                ELSE 'Обращение в поддержку'
            END
        WHERE escalation_reason IS NOT NULL OR manager_id IS NOT NULL
        """
    )
    op.create_check_constraint(
        QUEUE_FIELDS_CHECK,
        "chats",
        "(queued_at IS NULL) = (queue_topic IS NULL)",
    )
    op.drop_index(QUEUE_INDEX, table_name="chats")
    op.create_index(
        QUEUE_INDEX,
        "chats",
        ["queued_at", "id"],
        postgresql_where=sa.text("is_closed IS FALSE AND manager_id IS NULL AND queued_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(QUEUE_INDEX, table_name="chats")
    op.create_index(
        QUEUE_INDEX,
        "chats",
        ["is_closed", "escalation_reason", "manager_id", "last_message_at"],
    )
    op.drop_constraint(QUEUE_FIELDS_CHECK, "chats", type_="check")
    op.drop_column("chats", "status_version")
    op.drop_column("chats", "queue_topic")
    op.drop_column("chats", "queued_at")
