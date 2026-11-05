"""Initial chat, run, feedback, and audit tables.

Revision ID: 20261023_01
Revises:
"""

from alembic import op
import sqlalchemy as sa

revision = "20261023_01"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "app_users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "github_repositories",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner", sa.String(39), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("full_name_key", sa.String(140), nullable=False, unique=True),
        sa.Column("url", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "chat_conversations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("app_users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("repository_id", sa.Uuid(), sa.ForeignKey("github_repositories.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("title", sa.String(160)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("expires_at > created_at", name="ck_chat_conversations_expiry"),
        sa.UniqueConstraint("id", "user_id", name="uq_chat_conversations_owner"),
    )
    op.create_index("ix_chat_conversations_user_created", "chat_conversations", ["user_id", "created_at"])
    op.create_index("ix_chat_conversations_expires_at", "chat_conversations", ["expires_at"])
    op.create_table(
        "chat_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_messages_role"),
        sa.CheckConstraint("position > 0", name="ck_chat_messages_position"),
        sa.UniqueConstraint("conversation_id", "position", name="uq_chat_messages_position"),
        sa.UniqueConstraint("conversation_id", "id", name="uq_chat_messages_conversation_id"),
    )
    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_message_id", sa.Uuid(), nullable=False),
        sa.Column("assistant_message_id", sa.Uuid()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("answer_status", sa.String(32)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(64)),
        sa.ForeignKeyConstraint(
            ["conversation_id", "user_message_id"],
            ["chat_messages.conversation_id", "chat_messages.id"],
            ondelete="CASCADE", name="fk_agent_runs_user_message_same_chat",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "assistant_message_id"],
            ["chat_messages.conversation_id", "chat_messages.id"],
            ondelete="CASCADE", name="fk_agent_runs_answer_same_chat",
        ),
        sa.CheckConstraint("status IN ('running', 'completed', 'failed')", name="ck_agent_runs_status"),
        sa.CheckConstraint(
            "answer_status IS NULL OR answer_status IN "
            "('answered', 'partially_answered', 'failed', 'clarification_required', "
            "'not_available', 'out_of_scope')",
            name="ck_agent_runs_answer_status",
        ),
        sa.CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at",
            name="ck_agent_runs_finished_after_started",
        ),
        sa.UniqueConstraint("assistant_message_id", name="uq_agent_runs_answer"),
    )
    op.create_index("ix_agent_runs_conversation_started", "agent_runs", ["conversation_id", "started_at"])
    op.create_index(
        "uq_agent_runs_one_running_per_chat", "agent_runs", ["conversation_id"],
        unique=True, sqlite_where=sa.text("status = 'running'"),
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_table(
        "agent_run_steps",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("agent_name", sa.String(64), nullable=False),
        sa.Column("model_name", sa.String(100)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("error_code", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('completed', 'failed')", name="ck_agent_run_steps_status"),
        sa.CheckConstraint("duration_ms >= 0", name="ck_agent_run_steps_duration"),
        sa.CheckConstraint("input_tokens IS NULL OR input_tokens >= 0", name="ck_agent_run_steps_input_tokens"),
        sa.CheckConstraint("output_tokens IS NULL OR output_tokens >= 0", name="ck_agent_run_steps_output_tokens"),
    )
    op.create_index("ix_agent_run_steps_agent_created", "agent_run_steps", ["agent_name", "created_at"])
    op.create_table(
        "chat_feedback",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("assistant_message_id", sa.Uuid(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("reason_code", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["chat_conversations.id", "chat_conversations.user_id"],
            ondelete="CASCADE", name="fk_chat_feedback_owner_same_chat",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "assistant_message_id"],
            ["chat_messages.conversation_id", "chat_messages.id"],
            ondelete="CASCADE", name="fk_chat_feedback_answer_same_chat",
        ),
        sa.CheckConstraint("rating IN (-1, 1)", name="ck_chat_feedback_rating"),
        sa.UniqueConstraint("user_id", "assistant_message_id", name="uq_chat_feedback_user_answer"),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("actor_user_id", sa.Uuid()),
        sa.Column("conversation_id", sa.Uuid()),
        sa.Column("run_id", sa.Uuid()),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_audit_events_actor_created", "audit_events", ["actor_user_id", "created_at"])
    op.create_index("ix_audit_events_conversation_created", "audit_events", ["conversation_id", "created_at"])


def downgrade() -> None:
    op.drop_table("audit_events")
    op.drop_table("chat_feedback")
    op.drop_table("agent_run_steps")
    op.drop_table("agent_runs")
    op.drop_table("chat_messages")
    op.drop_table("chat_conversations")
    op.drop_table("github_repositories")
    op.drop_table("app_users")
