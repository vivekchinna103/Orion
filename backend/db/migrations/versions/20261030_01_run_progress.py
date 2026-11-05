"""Store user-safe progress milestones for chat answer runs.

Revision ID: 20261030_01
Revises: 20261027_01
"""

from alembic import op
import sqlalchemy as sa

revision = "20261030_01"
down_revision = "20261027_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_run_progress",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("task_id", sa.String(8)),
        sa.Column("agent_name", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "stage IN ('preparing', 'context', 'planning', 'agent', 'finalizing')",
            name="ck_agent_run_progress_stage",
        ),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'failed', 'blocked')",
            name="ck_agent_run_progress_status",
        ),
    )
    op.create_index("ix_agent_run_progress_run_id", "agent_run_progress", ["run_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_agent_run_progress_run_id", table_name="agent_run_progress")
    op.drop_table("agent_run_progress")
