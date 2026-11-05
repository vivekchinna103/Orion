"""Local-development chat history endpoints; not public multi-user auth."""

from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from .chat_schemas import (
    ChatList, ChatMessageList, ChatSummary, CreateChatRequest,
    RunProgressEventView, RunProgressView, SendChatMessageRequest, SendChatMessageResponse, UpdateChatRequest,
    MessageFeedbackView, SaveMessageFeedbackRequest,
)
from .chat_feedback import remove_message_feedback, save_message_feedback
from .chat_service import create_chat, delete_chat, get_chat, list_chats, list_messages, send_chat_message, update_chat
from .chat_memory import ChatThreadMemory
from .chat_progress import latest_run_progress, utc_time
from .db.session import get_db_session
from .errors import AppError
from .local_chat_access import get_local_chat_user_id
from .repository_urls import parse_public_github_repository_url
from .github.auth import use_github_token

chat_router = APIRouter(prefix="/api/v1/chats", tags=["chats"])


def get_chat_memory(request: Request) -> ChatThreadMemory:
    memory = getattr(request.app.state, "chat_memory", None)
    if memory is None:
        raise AppError("Chat memory is not configured.", status_code=503)
    return memory


@chat_router.post("", response_model=ChatSummary, status_code=201)
async def create_repository_chat(
    request: CreateChatRequest,
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
) -> ChatSummary:
    repository = parse_public_github_repository_url(request.repository_url)
    return await create_chat(session, user_id, repository)


@chat_router.get("", response_model=ChatList)
async def get_repository_chats(
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=200),
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
) -> ChatList:
    chats, next_cursor = await list_chats(session, user_id, limit=limit, cursor=cursor)
    return ChatList(chats=chats, next_cursor=next_cursor)


@chat_router.get("/{chat_id}", response_model=ChatSummary)
async def get_repository_chat(
    chat_id: UUID,
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
) -> ChatSummary:
    return await get_chat(session, user_id, chat_id)


@chat_router.get("/{chat_id}/messages", response_model=ChatMessageList)
async def get_repository_chat_messages(
    chat_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: int | None = Query(default=None, ge=0),
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
) -> ChatMessageList:
    return await list_messages(session, user_id, chat_id, limit=limit, cursor=cursor)


@chat_router.patch("/{chat_id}", response_model=ChatSummary)
async def update_repository_chat(
    chat_id: UUID,
    request: UpdateChatRequest,
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
) -> ChatSummary:
    return await update_chat(session, user_id, chat_id, **request.model_dump(exclude_unset=True))


@chat_router.put("/{chat_id}/messages/{message_id}/feedback", response_model=MessageFeedbackView)
async def save_repository_message_feedback(
    chat_id: UUID,
    message_id: UUID,
    request: SaveMessageFeedbackRequest,
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
) -> MessageFeedbackView:
    return await save_message_feedback(session, user_id, chat_id, message_id, request.rating)


@chat_router.delete("/{chat_id}/messages/{message_id}/feedback", status_code=204)
async def remove_repository_message_feedback(
    chat_id: UUID,
    message_id: UUID,
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    await remove_message_feedback(session, user_id, chat_id, message_id)
    return Response(status_code=204)


@chat_router.delete("/{chat_id}", status_code=204)
async def delete_repository_chat(
    chat_id: UUID,
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
    memory: ChatThreadMemory = Depends(get_chat_memory),
) -> Response:
    await delete_chat(session, user_id, chat_id, memory=memory)
    return Response(status_code=204)


@chat_router.get("/{chat_id}/progress", response_model=RunProgressView | None)
async def get_repository_chat_progress(
    chat_id: UUID,
    after_position: int = Query(default=0, ge=0),
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
) -> RunProgressView | None:
    await get_chat(session, user_id, chat_id)
    result = await latest_run_progress(session, chat_id, after_position=after_position)
    if result is None:
        return None
    run, events = result
    return RunProgressView(
        run_id=run.id, status=run.status,
        events=[RunProgressEventView(
            id=event.id, stage=event.stage, status=event.status,
            task_id=event.task_id, agent_name=event.agent_name,
            created_at=utc_time(event.created_at),
        ) for event in events],
    )


@chat_router.post("/{chat_id}/messages", response_model=SendChatMessageResponse)
async def ask_in_repository_chat(
    chat_id: UUID,
    http_request: Request,
    request: SendChatMessageRequest,
    user_id: UUID = Depends(get_local_chat_user_id),
    session: AsyncSession = Depends(get_db_session),
    memory: ChatThreadMemory = Depends(get_chat_memory),
    x_github_token: str | None = Header(default=None),
) -> SendChatMessageResponse:
    # The browser-supplied credential is request scoped and intentionally never stored.
    with use_github_token(x_github_token):
        return await send_chat_message(
            session, user_id, chat_id, request.question, memory=memory,
            progress_sessions=getattr(http_request.app.state, "db_session_factory", None),
        )
