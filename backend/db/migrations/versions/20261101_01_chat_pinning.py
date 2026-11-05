"""Persist sidebar chat pins.

Revision ID: 20261101_01
Revises: 20261030_01
"""

from alembic import op
import sqlalchemy as sa

revision = "20261101_01"
down_revision = "20261030_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_conversations", sa.Column(
        "is_pinned", sa.Boolean(), nullable=False, server_default=sa.text("0"),
    ))
    op.create_index(
        "ix_chat_conversations_user_pinned_created", "chat_conversations",
        ["user_id", "is_pinned", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_chat_conversations_user_pinned_created", table_name="chat_conversations")
    op.drop_column("chat_conversations", "is_pinned")
