"""Physical expiry of chat records and their separate checkpoint threads."""

import asyncio
from datetime import datetime, timezone
from uuid import UUID

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .db import AuditEvent, ChatConversation
from .logging_config import logger


CLEANUP_INTERVAL_SECONDS = 60 * 60
CLEANUP_BATCH_SIZE = 100


async def cleanup_expired_chats(
    sessions: async_sessionmaker[AsyncSession],
    checkpointer: AsyncSqliteSaver,
    *,
    now: datetime | None = None,
    batch_size: int = CLEANUP_BATCH_SIZE,
) -> int:
    """Delete only expired chat IDs, checkpoint first, then SQL with cascades.

    Re-running is safe. A failed checkpoint delete leaves the chat untouched;
    a failed SQL delete leaves the chat discoverable for the next pass.
    """
    if batch_size < 1:
        raise ValueError("Cleanup batch size must be positive.")
    cutoff = now or datetime.now(timezone.utc)
    if cutoff.tzinfo is None:
        raise ValueError("Cleanup cutoff must be timezone-aware.")
    cutoff = cutoff.astimezone(timezone.utc)
    cursor: tuple[datetime, UUID] | None = None
    removed = 0
    failed = 0

    while True:
        query = (
            select(ChatConversation.id, ChatConversation.expires_at)
            .where(ChatConversation.expires_at <= cutoff)
            .order_by(ChatConversation.expires_at, ChatConversation.id)
            .limit(batch_size)
        )
        if cursor is not None:
            expiry, chat_id = cursor
            query = query.where(or_(
                ChatConversation.expires_at > expiry,
                and_(ChatConversation.expires_at == expiry, ChatConversation.id > chat_id),
            ))
        async with sessions() as session:
            rows = (await session.execute(query)).all()
        if not rows:
            break

        for chat_id, expiry in rows:
            try:
                await checkpointer.adelete_thread(str(chat_id))
                async with sessions() as session:
                    async with session.begin():
                        result = await session.execute(
                            delete(ChatConversation).where(
                                ChatConversation.id == chat_id,
                                ChatConversation.expires_at <= cutoff,
                            )
                        )
                        if result.rowcount:
                            session.add(AuditEvent(
                                conversation_id=chat_id, event_type="chat_expired_deleted",
                                outcome="success",
                            ))
                removed += bool(result.rowcount)
            except Exception:
                # Do not delete SQL first: checkpoint data would become orphaned
                # and the expired chat ID could no longer be discovered to retry.
                failed += 1
                logger.error("chat.retention_item_failed", exc_info=True, extra={
                    "fields": {"conversation_id": str(chat_id)},
                })

        cursor = rows[-1][1], rows[-1][0]
        if len(rows) < batch_size:
            break

    logger.info("chat.retention_pass_completed", extra={"fields": {
        "removed": removed, "failed": failed,
    }})
    return removed


async def run_chat_retention_loop(
    sessions: async_sessionmaker[AsyncSession], checkpointer: AsyncSqliteSaver,
) -> None:
    """Run on startup and hourly while this application process is alive."""
    while True:
        try:
            await cleanup_expired_chats(sessions, checkpointer)
        except Exception:
            logger.error("chat.retention_pass_failed", exc_info=True)
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)


async def _run_once() -> int:
    """Operational one-shot for a deployment scheduler or local maintenance."""
    from .chat_checkpoints import open_chat_checkpointer
    from .db.session import create_database

    engine, sessions = create_database()
    try:
        async with open_chat_checkpointer() as checkpointer:
            return await cleanup_expired_chats(sessions, checkpointer)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    print(f"Expired chats removed: {asyncio.run(_run_once())}")
