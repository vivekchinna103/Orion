"""Application tables; LangGraph checkpoints use their own persistence schema.

The chat service must set ``created_at`` and ``expires_at`` from the same UTC
instant, with ``expires_at = created_at + timedelta(days=15)``. The database
guards chronology; the service enforces the exact retention duration.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class DatabaseBase(DeclarativeBase):
    pass


class AppUser(DatabaseBase):
    """Internal user identity; authentication/provider mapping comes later."""

    __tablename__ = "app_users"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    conversations: Mapped[list[ChatConversation]] = relationship(
        back_populates="user", passive_deletes=True
    )


class GitHubRepository(DatabaseBase):
    """Canonical repository identity, shared by chats without sharing memory."""

    __tablename__ = "github_repositories"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    owner: Mapped[str] = mapped_column(String(39), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    full_name_key: Mapped[str] = mapped_column(String(140), nullable=False, unique=True)
    url: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    conversations: Mapped[list[ChatConversation]] = relationship(
        back_populates="repository", passive_deletes=True
    )


class ChatConversation(DatabaseBase):
    """One user's chat about one immutable GitHub repository."""

    __tablename__ = "chat_conversations"
    __table_args__ = (
        CheckConstraint("expires_at > created_at", name="ck_chat_conversations_expiry"),
        UniqueConstraint("id", "user_id", name="uq_chat_conversations_owner"),
        Index("ix_chat_conversations_user_created", "user_id", "created_at"),
        Index("ix_chat_conversations_user_pinned_created", "user_id", "is_pinned", "created_at", "id"),
        Index("ix_chat_conversations_expires_at", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("app_users.id", ondelete="RESTRICT"), nullable=False
    )
    repository_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("github_repositories.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str | None] = mapped_column(String(160))
    is_pinned: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=func.false()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    user: Mapped[AppUser] = relationship(back_populates="conversations")
    repository: Mapped[GitHubRepository] = relationship(back_populates="conversations")
    messages: Mapped[list[ChatMessage]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", passive_deletes=True
    )
    runs: Mapped[list[AgentRun]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", passive_deletes=True
    )
    feedback: Mapped[list[ChatFeedback]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", passive_deletes=True
    )
    memory_summary: Mapped[ChatMemorySummary | None] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", passive_deletes=True,
        uselist=False,
    )


class ChatMessage(DatabaseBase):
    """Only user questions and final user-visible assistant answers."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_messages_role"),
        CheckConstraint("position > 0", name="ck_chat_messages_position"),
        UniqueConstraint("conversation_id", "position", name="uq_chat_messages_position"),
        # Enables composite FKs to ensure runs/feedback refer to this same chat.
        UniqueConstraint("conversation_id", "id", name="uq_chat_messages_conversation_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(12), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    conversation: Mapped[ChatConversation] = relationship(back_populates="messages")


class ChatMemorySummary(DatabaseBase):
    """Derived, bounded conversation context; never a source of GitHub truth."""

    __tablename__ = "chat_memory_summaries"
    __table_args__ = (
        CheckConstraint("through_position >= 0", name="ck_chat_memory_summary_position"),
    )

    conversation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("chat_conversations.id", ondelete="CASCADE"), primary_key=True,
    )
    through_position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(),
    )

    conversation: Mapped[ChatConversation] = relationship(back_populates="memory_summary")


class AgentRun(DatabaseBase):
    """One attempt to answer a user question, including failed attempts."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "user_message_id"],
            ["chat_messages.conversation_id", "chat_messages.id"],
            ondelete="CASCADE",
            name="fk_agent_runs_user_message_same_chat",
        ),
        ForeignKeyConstraint(
            ["conversation_id", "assistant_message_id"],
            ["chat_messages.conversation_id", "chat_messages.id"],
            ondelete="CASCADE",
            name="fk_agent_runs_answer_same_chat",
        ),
        CheckConstraint(
            "status IN ('running', 'completed', 'failed')", name="ck_agent_runs_status"
        ),
        CheckConstraint(
            "answer_status IS NULL OR answer_status IN "
            "('answered', 'partially_answered', 'failed', 'clarification_required', "
            "'not_available', 'out_of_scope')",
            name="ck_agent_runs_answer_status",
        ),
        CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at",
            name="ck_agent_runs_finished_after_started",
        ),
        UniqueConstraint("assistant_message_id", name="uq_agent_runs_answer"),
        Index("ix_agent_runs_conversation_started", "conversation_id", "started_at"),
        Index(
            "uq_agent_runs_one_running_per_chat", "conversation_id", unique=True,
            sqlite_where=text("status = 'running'"),
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False
    )
    user_message_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    assistant_message_id: Mapped[UUID | None] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    answer_status: Mapped[str | None] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))

    conversation: Mapped[ChatConversation] = relationship(
        back_populates="runs", foreign_keys=[conversation_id]
    )
    steps: Mapped[list[AgentRunStep]] = relationship(
        back_populates="run", cascade="all, delete-orphan", passive_deletes=True
    )
    progress_events: Mapped[list[AgentRunProgress]] = relationship(
        back_populates="run", cascade="all, delete-orphan", passive_deletes=True
    )


class AgentRunProgress(DatabaseBase):
    """Small user-safe milestones; no prompts, tool payloads or model output."""

    __tablename__ = "agent_run_progress"
    __table_args__ = (
        CheckConstraint(
            "stage IN ('preparing', 'context', 'planning', 'agent', 'finalizing')",
            name="ck_agent_run_progress_stage",
        ),
        CheckConstraint(
            "status IN ('running', 'completed', 'failed', 'blocked')",
            name="ck_agent_run_progress_status",
        ),
        Index("ix_agent_run_progress_run_id", "run_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False
    )
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(8))
    agent_name: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    run: Mapped[AgentRun] = relationship(back_populates="progress_events")


class AgentRunStep(DatabaseBase):
    """Per-agent operational metrics; never store prompts or tool responses."""

    __tablename__ = "agent_run_steps"
    __table_args__ = (
        CheckConstraint("status IN ('completed', 'failed')", name="ck_agent_run_steps_status"),
        CheckConstraint("duration_ms >= 0", name="ck_agent_run_steps_duration"),
        CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0", name="ck_agent_run_steps_input_tokens"
        ),
        CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0", name="ck_agent_run_steps_output_tokens"
        ),
        Index("ix_agent_run_steps_agent_created", "agent_name", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False
    )
    agent_name: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    run: Mapped[AgentRun] = relationship(back_populates="steps")


class ChatFeedback(DatabaseBase):
    """A user's current rating of one final assistant message."""

    __tablename__ = "chat_feedback"
    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["chat_conversations.id", "chat_conversations.user_id"],
            ondelete="CASCADE",
            name="fk_chat_feedback_owner_same_chat",
        ),
        ForeignKeyConstraint(
            ["conversation_id", "assistant_message_id"],
            ["chat_messages.conversation_id", "chat_messages.id"],
            ondelete="CASCADE",
            name="fk_chat_feedback_answer_same_chat",
        ),
        CheckConstraint("rating IN (-1, 1)", name="ck_chat_feedback_rating"),
        UniqueConstraint("user_id", "assistant_message_id", name="uq_chat_feedback_user_answer"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False
    )
    assistant_message_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    conversation: Mapped[ChatConversation] = relationship(
        back_populates="feedback", foreign_keys=[conversation_id]
    )


class AuditEvent(DatabaseBase):
    """Minimal audit trail intentionally not FK-linked to expiring chat rows.

    IDs are snapshots, so chat deletion does not erase the audit record. Do not
    put prompts, answers, repository content, or credentials in this table.
    Its separate retention policy must be defined before production use.
    """

    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_actor_created", "actor_user_id", "created_at"),
        Index("ix_audit_events_conversation_created", "conversation_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    actor_user_id: Mapped[UUID | None] = mapped_column(Uuid)
    conversation_id: Mapped[UUID | None] = mapped_column(Uuid)
    run_id: Mapped[UUID | None] = mapped_column(Uuid)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
