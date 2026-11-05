"""Persist one current rating per user and final assistant message."""

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .chat_schemas import MessageFeedbackView
from .chat_service import _as_utc, _lock_sqlite_writer, _owned_chat
from .db import AuditEvent, ChatFeedback, ChatMessage
from .errors import AppError
from .logging_config import logger


async def _feedback_target(
    session: AsyncSession, user_id: UUID, chat_id: UUID, message_id: UUID,
) -> ChatFeedback | None:
    await _owned_chat(session, user_id, chat_id)
    message = await session.scalar(select(ChatMessage).where(
        ChatMessage.id == message_id, ChatMessage.conversation_id == chat_id,
    ))
    if message is None:
        raise AppError("Message not found in this chat.", status_code=404)
    if message.role != "assistant":
        raise AppError("Feedback can only be given on assistant answers.", status_code=422)
    return await session.scalar(select(ChatFeedback).where(
        ChatFeedback.user_id == user_id, ChatFeedback.assistant_message_id == message_id,
        ChatFeedback.conversation_id == chat_id,
    ))


async def save_message_feedback(
    session: AsyncSession, user_id: UUID, chat_id: UUID, message_id: UUID, rating: int,
) -> MessageFeedbackView:
    if type(rating) is not int or rating not in (-1, 1):
        raise AppError("Rating must be the integer 1 or -1.", status_code=422)
    async with session.begin():
        # Serialize read/create/update with deletion and duplicate submissions.
        await _lock_sqlite_writer(session)
        feedback = await _feedback_target(session, user_id, chat_id, message_id)
        changed = feedback is None or feedback.rating != rating
        now = datetime.now(timezone.utc)
        if feedback is None:
            feedback = ChatFeedback(
                conversation_id=chat_id, user_id=user_id, assistant_message_id=message_id,
                rating=rating, created_at=now, updated_at=now,
            )
            session.add(feedback)
        elif changed:
            feedback.rating = rating
            feedback.reason_code = None
            feedback.updated_at = now
        if changed:
            session.add(AuditEvent(
                actor_user_id=user_id, conversation_id=chat_id,
                event_type="chat_feedback_saved", outcome="positive" if rating == 1 else "negative",
            ))
        response = MessageFeedbackView(
            assistant_message_id=message_id, rating=feedback.rating,
            created_at=_as_utc(feedback.created_at), updated_at=_as_utc(feedback.updated_at),
        )
    logger.info("chat.feedback_saved", extra={"fields": {
        "conversation_id": str(chat_id), "message_id": str(message_id),
        "rating": rating, "changed": changed,
    }})
    return response


async def remove_message_feedback(
    session: AsyncSession, user_id: UUID, chat_id: UUID, message_id: UUID,
) -> None:
    async with session.begin():
        await _lock_sqlite_writer(session)
        feedback = await _feedback_target(session, user_id, chat_id, message_id)
        changed = feedback is not None
        if feedback is not None:
            await session.delete(feedback)
            session.add(AuditEvent(
                actor_user_id=user_id, conversation_id=chat_id,
                event_type="chat_feedback_removed", outcome="success",
            ))
    logger.info("chat.feedback_removed", extra={"fields": {
        "conversation_id": str(chat_id), "message_id": str(message_id), "changed": changed,
    }})
