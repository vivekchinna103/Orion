"""Non-destructive production persistence smoke test.

Uses a rolled-back SQL transaction for application data and removes the
temporary LangGraph checkpoint thread after verifying it can be restored.
Never prints connection strings or credentials.
"""

import asyncio
from uuid import uuid4

from sqlalchemy import select, text

from backend.chat_checkpoints import open_chat_checkpointer
from backend.chat_memory import ChatThreadMemory
from backend.db import AppUser
from backend.db.session import create_database


async def verify() -> None:
    engine, sessions = create_database()
    checkpoint_chat_id = uuid4()
    try:
        async with sessions() as session:
            async with session.begin():
                revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
                temporary_user = AppUser()
                session.add(temporary_user)
                await session.flush()
                restored_id = await session.scalar(
                    select(AppUser.id).where(AppUser.id == temporary_user.id)
                )
                if restored_id != temporary_user.id:
                    raise RuntimeError("Application database write/read verification failed.")
                print(f"application_database=ok migration={revision}")
                await session.rollback()

        async with open_chat_checkpointer() as checkpointer:
            memory = ChatThreadMemory(checkpointer)
            user_message_id, assistant_message_id = uuid4(), uuid4()
            await memory.record_completed_turn(
                checkpoint_chat_id, user_message_id, assistant_message_id,
            )
            restored = await memory.recent_turns(checkpoint_chat_id)
            if restored != [{
                "user_message_id": str(user_message_id),
                "assistant_message_id": str(assistant_message_id),
            }]:
                raise RuntimeError("Checkpoint write/read verification failed.")
            await memory.delete_thread(checkpoint_chat_id)
            print("langgraph_checkpointer=ok cleanup=ok")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(verify())
