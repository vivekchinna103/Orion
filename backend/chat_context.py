"""Load prior completed turns from the SQL transcript for one owned chat."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from .chat_memory import ChatThreadMemory, MAX_RECENT_TURNS, TurnReference
from .db import AgentRun, ChatMessage
from .logging_config import logger


MAX_CONTEXT_TURNS = 4


@dataclass(frozen=True)
class ChatTurn:
    question: str
    answer: str
    answer_position: int = 0


async def _turns_from_references(
    session: AsyncSession, chat_id: UUID, references: list[TurnReference],
) -> list[ChatTurn]:
    references = references[-MAX_CONTEXT_TURNS:]
    ids = [UUID(identifier) for item in references for identifier in item.values()]
    messages = (await session.scalars(
        select(ChatMessage).where(
            ChatMessage.conversation_id == chat_id, ChatMessage.id.in_(ids),
        )
    )).all()
    by_id = {message.id: message for message in messages}
    turns = []
    for item in references:
        question = by_id.get(UUID(item["user_message_id"]))
        answer = by_id.get(UUID(item["assistant_message_id"]))
        if question and answer and question.role == "user" and answer.role == "assistant":
            turns.append(ChatTurn(
                question=question.content, answer=answer.content,
                answer_position=answer.position,
            ))
    return turns


async def _completed_references(
    session: AsyncSession, chat_id: UUID,
) -> list[TurnReference]:
    """SQL is authoritative, including after a missed checkpoint write."""
    answer = aliased(ChatMessage)
    rows = (await session.execute(
        select(AgentRun.user_message_id, AgentRun.assistant_message_id)
        .join(answer, AgentRun.assistant_message_id == answer.id)
        .where(AgentRun.conversation_id == chat_id, AgentRun.status == "completed")
        .order_by(answer.position.desc())
        .limit(MAX_RECENT_TURNS)
    )).all()
    return [TurnReference(
        user_message_id=str(user_id), assistant_message_id=str(assistant_id),
    ) for user_id, assistant_id in reversed(rows)]


async def load_recent_context(
    session: AsyncSession, chat_id: UUID, memory: ChatThreadMemory,
) -> list[ChatTurn]:
    references = await _completed_references(session, chat_id)
    try:
        if await memory.reconcile_completed_turns(chat_id, references):
            logger.info("chat.checkpoint_reconciled", extra={"fields": {
                "conversation_id": str(chat_id), "completed_turns": len(references),
            }})
    except Exception:
        # A checkpoint problem cannot make SQL-backed conversation context
        # disappear. The next request can try to repair the thread again.
        logger.warning("chat.checkpoint_reconciliation_failed", exc_info=True, extra={
            "fields": {"conversation_id": str(chat_id)},
        })
    return await _turns_from_references(session, chat_id, references)
