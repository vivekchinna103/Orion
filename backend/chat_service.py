"""Repository-bound chat history and conversation execution."""

import asyncio
import base64
import binascii
import json
from collections.abc import Awaitable
from datetime import datetime, timedelta, timezone
from typing import TypeVar
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker

from .agents.workflow import RepositoryWorkflow
from .agents.context_resolver import ContextResolver
from .agents.planning_schema import PlanningDecision
from .chat_context import load_recent_context
from .chat_compaction import prepare_context
from .chat_schemas import ChatMessageList, ChatMessageView, ChatSummary, SendChatMessageResponse
from .chat_memory import ChatThreadMemory
from .chat_progress import ProgressEvent, ProgressRecorder
from .db import AgentRun, AgentRunProgress, AppUser, AuditEvent, ChatConversation, ChatFeedback, ChatMessage, GitHubRepository
from .errors import AppError
from .logging_config import logger
from .repository_urls import ParsedRepositoryUrl
from .models import RoutedAgentAnswer

CHAT_LIFETIME = timedelta(days=15)
STALE_RUN_AGE = timedelta(minutes=30)
RESPONSE_DEADLINE_SECONDS = 180.0
RESPONSE_DEADLINE_MESSAGE = (
    "This investigation is taking longer than expected, so I stopped it after 3 minutes. "
    "I did not generate an answer because the available evidence was incomplete. "
    "Please try again, or narrow the request to a specific file, pull request, issue, or commit."
)
_T = TypeVar("_T")


class _ResponseDeadlineExceeded(Exception):
    pass


async def _await_before_deadline(awaitable: Awaitable[_T], deadline_at: float) -> _T:
    """Return at the shared deadline even if provider cleanup is slow."""
    task = asyncio.create_task(awaitable)
    remaining = max(0.0, deadline_at - asyncio.get_running_loop().time())
    done, _ = await asyncio.wait({task}, timeout=remaining)
    if task in done:
        return task.result()

    task.cancel()

    def consume_completion(completed: asyncio.Task) -> None:
        try:
            completed.result()
        except asyncio.CancelledError:
            logger.info("chat.deadline_cleanup_completed")
        except Exception:
            logger.warning("chat.deadline_cleanup_failed", exc_info=True)

    task.add_done_callback(consume_completion)
    logger.warning("chat.response_deadline_exceeded", extra={"fields": {
        "deadline_seconds": RESPONSE_DEADLINE_SECONDS,
    }})
    raise _ResponseDeadlineExceeded


def _deadline_answer() -> RoutedAgentAnswer:
    plan = PlanningDecision(
        outcome="unavailable", tasks=[], message=RESPONSE_DEADLINE_MESSAGE,
    )
    return RoutedAgentAnswer(
        answer=RESPONSE_DEADLINE_MESSAGE, tool_calls=[], planning=plan,
        status="not_available",
    )


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _chat_view(chat: ChatConversation, repo: GitHubRepository) -> ChatSummary:
    return ChatSummary(
        id=chat.id, repository_url=repo.url, title=chat.title,
        is_pinned=chat.is_pinned,
        created_at=_as_utc(chat.created_at), expires_at=_as_utc(chat.expires_at),
    )


def _message_view(message: ChatMessage, feedback_rating: int | None = None) -> ChatMessageView:
    return ChatMessageView(
        id=message.id, position=message.position, role=message.role,
        content=message.content, created_at=_as_utc(message.created_at),
        feedback_rating=feedback_rating,
    )


def _encode_cursor(chat: ChatConversation) -> str:
    created_at = _as_utc(chat.created_at)
    value = json.dumps([chat.is_pinned, created_at.isoformat(), str(chat.id)]).encode()
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[bool, datetime, UUID]:
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if not isinstance(value, list) or len(value) not in (2, 3):
            raise ValueError("invalid cursor shape")
        # Accept cursors issued before chat pinning was introduced.
        if len(value) == 2:
            value.insert(0, False)
        if type(value[0]) is not bool:
            raise ValueError("invalid pinned flag")
        if not isinstance(value[1], str) or not isinstance(value[2], str):
            raise ValueError("invalid cursor values")
        created_at, chat_id = datetime.fromisoformat(value[1]), UUID(value[2])
        if created_at.tzinfo is None:
            raise ValueError("cursor must include a timezone")
        return value[0], created_at, chat_id
    except (ValueError, TypeError, UnicodeDecodeError, binascii.Error) as error:
        raise AppError("Invalid chat cursor.", status_code=422) from error


async def _lock_sqlite_writer(session: AsyncSession) -> None:
    # SQLite has no SELECT FOR UPDATE. Acquire its write lock before reading
    # message positions or checking the one-active-run invariant.
    if session.get_bind().dialect.name == "sqlite":
        await session.execute(text("BEGIN IMMEDIATE"))


async def _owned_chat(
    session: AsyncSession, user_id: UUID, chat_id: UUID, *, lock: bool = False,
) -> tuple[ChatConversation, GitHubRepository]:
    query = (
        select(ChatConversation, GitHubRepository)
        .join(GitHubRepository, ChatConversation.repository_id == GitHubRepository.id)
        .where(
            ChatConversation.id == chat_id,
            ChatConversation.user_id == user_id,
            ChatConversation.expires_at > datetime.now(timezone.utc),
        )
    )
    if lock:
        query = query.with_for_update(of=ChatConversation)
    row = (await session.execute(query)).one_or_none()
    if row is None:
        raise AppError("Chat not found or expired.", status_code=404)
    return row


async def create_chat(
    session: AsyncSession, user_id: UUID, repository: ParsedRepositoryUrl,
) -> ChatSummary:
    if len(repository.owner) > 39 or len(repository.repository) > 100:
        raise AppError("Repository owner or name is too long.", status_code=422)
    now = datetime.now(timezone.utc)
    key = f"{repository.owner}/{repository.repository}".lower()
    async with session.begin():
        await _lock_sqlite_writer(session)
        user = await session.get(AppUser, user_id)
        if user is None:
            session.add(AppUser(id=user_id))
        repo = (await session.scalars(
            select(GitHubRepository).where(GitHubRepository.full_name_key == key)
        )).one_or_none()
        if repo is None:
            repo = GitHubRepository(
                owner=repository.owner, name=repository.repository,
                full_name_key=key, url=repository.normalized_url,
            )
            session.add(repo)
            await session.flush()
        chat = ChatConversation(
            user_id=user_id, repository_id=repo.id,
            created_at=now, expires_at=now + CHAT_LIFETIME,
        )
        session.add(chat)
        await session.flush()
        session.add(AuditEvent(
            actor_user_id=user_id, conversation_id=chat.id,
            event_type="chat_created", outcome="success",
        ))
    logger.info("chat.created", extra={"fields": {"conversation_id": str(chat.id)}})
    return _chat_view(chat, repo)


async def get_chat(session: AsyncSession, user_id: UUID, chat_id: UUID) -> ChatSummary:
    chat, repo = await _owned_chat(session, user_id, chat_id)
    return _chat_view(chat, repo)


async def set_chat_pinned(
    session: AsyncSession, user_id: UUID, chat_id: UUID, is_pinned: bool,
) -> ChatSummary:
    return await update_chat(session, user_id, chat_id, is_pinned=is_pinned)


async def update_chat(
    session: AsyncSession, user_id: UUID, chat_id: UUID,
    *, is_pinned: bool | None = None, title: str | None = None,
) -> ChatSummary:
    if title is not None:
        title = title.strip()
        if not title or len(title) > 160:
            raise AppError("Chat name must be between 1 and 160 characters.", status_code=422)
    async with session.begin():
        await _lock_sqlite_writer(session)
        chat, repo = await _owned_chat(session, user_id, chat_id, lock=True)
        title_changed = title is not None and chat.title != title
        if title_changed:
            chat.title = title
            session.add(AuditEvent(
                actor_user_id=user_id, conversation_id=chat_id,
                event_type="chat_renamed", outcome="success",
            ))
        if is_pinned is not None and chat.is_pinned != is_pinned:
            chat.is_pinned = is_pinned
            session.add(AuditEvent(
                actor_user_id=user_id, conversation_id=chat_id,
                event_type="chat_pinned" if is_pinned else "chat_unpinned", outcome="success",
            ))
    logger.info("chat.updated", extra={"fields": {
        "conversation_id": str(chat_id), "is_pinned": chat.is_pinned,
        "title_changed": title_changed,
    }})
    return _chat_view(chat, repo)


async def delete_chat(
    session: AsyncSession, user_id: UUID, chat_id: UUID, *, memory: ChatThreadMemory,
) -> None:
    """Delete an owned chat, checkpoint first, then cascaded SQL records."""
    async with session.begin():
        await _lock_sqlite_writer(session)
        chat, _ = await _owned_chat(session, user_id, chat_id, lock=True)
        running = await session.scalar(select(AgentRun).where(
            AgentRun.conversation_id == chat_id, AgentRun.status == "running",
            AgentRun.started_at > datetime.now(timezone.utc) - STALE_RUN_AGE,
        ))
        if running is not None:
            raise AppError("Wait for the current answer to finish before deleting this chat.", status_code=409)
        try:
            await memory.delete_thread(chat_id)
        except Exception as error:
            logger.error("chat.checkpoint_delete_failed", exc_info=True, extra={
                "fields": {"conversation_id": str(chat_id)},
            })
            raise AppError("Chat could not be deleted. Please try again.", status_code=503) from error
        await session.delete(chat)
        session.add(AuditEvent(
            actor_user_id=user_id, conversation_id=chat_id,
            event_type="chat_deleted", outcome="success",
        ))
    logger.info("chat.deleted", extra={"fields": {"conversation_id": str(chat_id)}})


async def list_chats(
    session: AsyncSession, user_id: UUID, *, limit: int, cursor: str | None,
) -> tuple[list[ChatSummary], str | None]:
    query = (
        select(ChatConversation, GitHubRepository)
        .join(GitHubRepository, ChatConversation.repository_id == GitHubRepository.id)
        .where(
            ChatConversation.user_id == user_id,
            ChatConversation.expires_at > datetime.now(timezone.utc),
        )
        .order_by(ChatConversation.is_pinned.desc(), ChatConversation.created_at.desc(), ChatConversation.id.desc())
        .limit(limit + 1)
    )
    if cursor:
        is_pinned, created_at, chat_id = _decode_cursor(cursor)
        query = query.where(or_(
            and_(ChatConversation.is_pinned.is_(False), is_pinned),
            and_(ChatConversation.is_pinned.is_(is_pinned), or_(
                ChatConversation.created_at < created_at,
                and_(ChatConversation.created_at == created_at, ChatConversation.id < chat_id),
            )),
        ))
    rows = (await session.execute(query)).all()
    page = rows[:limit]
    next_cursor = _encode_cursor(page[-1][0]) if len(rows) > limit else None
    return [_chat_view(chat, repo) for chat, repo in page], next_cursor


async def list_messages(
    session: AsyncSession, user_id: UUID, chat_id: UUID, *, limit: int, cursor: int | None,
) -> ChatMessageList:
    await _owned_chat(session, user_id, chat_id)
    query = (
        select(ChatMessage, ChatFeedback.rating)
        .outerjoin(ChatFeedback, and_(
            ChatFeedback.assistant_message_id == ChatMessage.id,
            ChatFeedback.conversation_id == ChatMessage.conversation_id,
            ChatFeedback.user_id == user_id,
        ))
        .where(ChatMessage.conversation_id == chat_id)
        .order_by(ChatMessage.position)
        .limit(limit + 1)
    )
    if cursor is not None:
        query = query.where(ChatMessage.position > cursor)
    rows = (await session.execute(query)).all()
    page = rows[:limit]
    return ChatMessageList(
        messages=[_message_view(message, rating) for message, rating in page],
        next_cursor=page[-1][0].position if len(rows) > limit else None,
    )


async def send_chat_message(
    session: AsyncSession, user_id: UUID, chat_id: UUID, question: str,
    *, memory: ChatThreadMemory | None = None,
    progress_sessions: async_sessionmaker[AsyncSession] | None = None,
) -> SendChatMessageResponse:
    now = datetime.now(timezone.utc)
    async with session.begin():
        await _lock_sqlite_writer(session)
        chat, repo = await _owned_chat(session, user_id, chat_id, lock=True)
        running = (await session.scalars(
            select(AgentRun).where(
                AgentRun.conversation_id == chat_id, AgentRun.status == "running"
            )
        )).one_or_none()
        if running is not None:
            started_at = _as_utc(running.started_at)
            if started_at > now - STALE_RUN_AGE:
                raise AppError("A question is already running in this chat.", status_code=409)
            running.status = "failed"
            running.error_code = "stale_run"
            running.finished_at = now
        position = (await session.scalar(
            select(func.coalesce(func.max(ChatMessage.position), 0)).where(
                ChatMessage.conversation_id == chat_id
            )
        )) + 1
        user_message = ChatMessage(
            conversation_id=chat_id, position=position, role="user", content=question
        )
        session.add(user_message)
        await session.flush()
        run = AgentRun(
            conversation_id=chat_id, user_message_id=user_message.id, status="running"
        )
        session.add(run)
        await session.flush()
        session.add(AgentRunProgress(run_id=run.id, stage="preparing", status="running"))
        session.add(AuditEvent(
            actor_user_id=user_id, conversation_id=chat_id, run_id=run.id,
            event_type="answer_started", outcome="started",
        ))
    logger.info("chat.question_saved", extra={"fields": {
        "conversation_id": str(chat_id), "run_id": str(run.id),
    }})
    run_id = run.id
    response_deadline_at = asyncio.get_running_loop().time() + RESPONSE_DEADLINE_SECONDS
    recorder = ProgressRecorder(progress_sessions, run_id) if progress_sessions else None

    async def progress(stage: str, status: str) -> None:
        if recorder:
            await recorder.emit(ProgressEvent(stage=stage, status=status))

    try:
        repository = ParsedRepositoryUrl(owner=repo.owner, repository=repo.name)
        context_turns = []
        memory_summary = None
        if memory is not None:
            await progress("context", "running")
            async with session.begin():
                context_turns = await load_recent_context(session, chat_id, memory)
            if context_turns:
                prepared = await prepare_context(session, chat_id, context_turns)
                context_turns = prepared.turns
                memory_summary = prepared.summary
            await progress("context", "completed")
        await progress("preparing", "completed")
        try:
            if context_turns:
                resolver = ContextResolver()
                resolution = await _await_before_deadline(resolver.resolve(
                    question, context_turns, repository,
                    **({"summary": memory_summary} if memory_summary else {}),
                ), response_deadline_at)
                if resolution.outcome == "clarify":
                    await progress("planning", "running")
                    result = RoutedAgentAnswer(
                        answer=resolution.message, tool_calls=[],
                        planning=PlanningDecision(
                            outcome="clarify", tasks=[], message=resolution.message,
                        ),
                        status="clarification_required",
                    )
                    await progress("planning", "completed")
                else:
                    options = {"progress": recorder.emit} if recorder else {}
                    result = await _await_before_deadline(
                        RepositoryWorkflow(repository, **options).answer(resolution.question),
                        response_deadline_at,
                    )
            else:
                options = {"progress": recorder.emit} if recorder else {}
                result = await _await_before_deadline(
                    RepositoryWorkflow(repository, **options).answer(question),
                    response_deadline_at,
                )
        except _ResponseDeadlineExceeded:
            result = _deadline_answer()
        async with session.begin():
            await _lock_sqlite_writer(session)
            await _owned_chat(session, user_id, chat_id, lock=True)
            await session.refresh(run)
            if run.status != "running":
                raise AppError("The question run is no longer active.", status_code=409)
            answer_position = (await session.scalar(
                select(func.max(ChatMessage.position)).where(
                    ChatMessage.conversation_id == chat_id
                )
            )) + 1
            assistant_message = ChatMessage(
                conversation_id=chat_id, position=answer_position,
                role="assistant", content=result.answer,
            )
            session.add(assistant_message)
            await session.flush()
            run.assistant_message_id = assistant_message.id
            run.answer_status = result.status
            run.status = "completed"
            run.finished_at = datetime.now(timezone.utc)
            session.add(AuditEvent(
                actor_user_id=user_id, conversation_id=chat_id, run_id=run.id,
                event_type="answer_completed", outcome=result.status,
            ))
    except Exception:
        try:
            async with session.begin():
                await _lock_sqlite_writer(session)
                current_run = await session.get(
                    AgentRun, run_id, with_for_update=True, populate_existing=True
                )
                if current_run is not None and current_run.status == "running":
                    current_run.status = "failed"
                    current_run.error_code = "workflow_failed"
                    current_run.finished_at = datetime.now(timezone.utc)
                    session.add(AuditEvent(
                        actor_user_id=user_id, conversation_id=chat_id, run_id=run_id,
                        event_type="answer_failed", outcome="failed",
                    ))
            logger.warning("chat.answer_failed", extra={"fields": {
                "conversation_id": str(chat_id), "run_id": str(run_id),
            }})
        except SQLAlchemyError:
            logger.error("chat.failure_recording_failed", exc_info=True, extra={"fields": {
                "conversation_id": str(chat_id), "run_id": str(run_id),
            }})
        raise

    # Capture the committed response before a best-effort checkpoint transaction
    # can roll back and expire the ORM objects (e.g. another tab deletes the chat).
    response = SendChatMessageResponse(
        user_message=_message_view(user_message),
        assistant_message=_message_view(assistant_message),
        result=result,
    )
    logger.info("chat.answer_saved", extra={"fields": {
        "conversation_id": str(chat_id), "run_id": str(run.id), "status": result.status,
    }})
    if memory is not None:
        try:
            # Serialize with explicit deletion so a just-finished answer cannot
            # recreate a checkpoint after its SQL conversation has been removed.
            async with session.begin():
                await _lock_sqlite_writer(session)
                await _owned_chat(session, user_id, chat_id)
                await memory.record_completed_turn(chat_id, user_message.id, assistant_message.id)
        except Exception:
            # SQL owns the durable transcript. A checkpoint failure must not
            # turn an already committed answer into a failed API response.
            logger.warning("chat.checkpoint_write_failed", exc_info=True, extra={"fields": {
                "conversation_id": str(chat_id), "run_id": str(run_id),
            }})
    return response
