"""Add derived per-chat memory summaries.

Revision ID: 20261027_01
Revises: 20261023_01
"""

from alembic import op
import sqlalchemy as sa

revision = "20261027_01"
down_revision = "20261023_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_memory_summaries",
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("through_position", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("through_position >= 0", name="ck_chat_memory_summary_position"),
    )


def downgrade() -> None:
    op.drop_table("chat_memory_summaries")
