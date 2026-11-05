"""Run-scoped, user-safe progress events for the chat UI."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .db import AgentRun, AgentRunProgress, ChatMessage
from .logging_config import logger


@dataclass(frozen=True)
class ProgressEvent:
    stage: str
    status: str
    task_id: str | None = None
    agent_name: str | None = None


ProgressSink = Callable[[ProgressEvent], Awaitable[None]]


class ProgressRecorder:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], run_id: UUID):
        self.sessions = sessions
        self.run_id = run_id

    async def emit(self, event: ProgressEvent) -> None:
        # Progress visibility must never change the answer's outcome.
        try:
            async with self.sessions() as session:
                async with session.begin():
                    session.add(AgentRunProgress(
                        run_id=self.run_id, stage=event.stage, status=event.status,
                        task_id=event.task_id, agent_name=event.agent_name,
                    ))
        except Exception:
            logger.warning("chat.progress_write_failed", exc_info=True, extra={
                "fields": {"run_id": str(self.run_id), "stage": event.stage},
            })


async def latest_run_progress(
    session: AsyncSession, chat_id: UUID, *, after_position: int,
) -> tuple[AgentRun, list[AgentRunProgress]] | None:
    run = (await session.scalars(
        select(AgentRun)
        .join(ChatMessage, AgentRun.user_message_id == ChatMessage.id)
        .where(
            AgentRun.conversation_id == chat_id,
            AgentRun.status == "running",
            ChatMessage.position > after_position,
        )
        .order_by(ChatMessage.position.desc())
        .limit(1)
    )).one_or_none()
    if run is None:
        return None
    events = (await session.scalars(
        select(AgentRunProgress)
        .where(AgentRunProgress.run_id == run.id)
        .order_by(AgentRunProgress.id)
    )).all()
    return run, list(events)


def utc_time(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
