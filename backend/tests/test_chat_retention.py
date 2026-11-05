import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import func, select

from backend.chat_checkpoints import open_chat_checkpointer
from backend.chat_memory import ChatThreadMemory
from backend.chat_retention import cleanup_expired_chats
from backend.chat_service import create_chat
from backend.db import (
    AgentRun, AgentRunStep, AuditEvent, ChatConversation, ChatFeedback,
    ChatMemorySummary, ChatMessage, DatabaseBase,
)
from backend.db.session import create_database
from backend.repository_urls import ParsedRepositoryUrl


class ChatRetentionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = Path(__file__).resolve().parents[1] / "data"
        with tempfile.NamedTemporaryFile(dir=directory, suffix=".sqlite3", delete=False) as temporary:
            self.database_path = Path(temporary.name)
        self.environment = patch.dict(os.environ, {
            "DATABASE_URL": f"sqlite+aiosqlite:///{self.database_path.as_posix()}",
        })
        self.environment.start()
        self.engine, self.sessions = create_database()
        async with self.engine.begin() as connection:
            await connection.run_sync(DatabaseBase.metadata.create_all)
        self.user_id = uuid4()
        self.cutoff = datetime.now(timezone.utc).replace(microsecond=0)

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.environment.stop()
        checkpoint = self.database_path.with_name(
            f"{self.database_path.stem}-checkpoints.sqlite3"
        )
        for path in (
            self.database_path, checkpoint,
            checkpoint.with_name(checkpoint.name + "-wal"),
            checkpoint.with_name(checkpoint.name + "-shm"),
        ):
            path.unlink(missing_ok=True)

    async def _chat(self, *, expired: bool):
        async with self.sessions() as session:
            chat = await create_chat(
                session, self.user_id,
                ParsedRepositoryUrl(owner="FastAPI", repository="fastapi"),
            )
            async with session.begin():
                row = await session.get(ChatConversation, chat.id)
                if expired:
                    row.created_at = self.cutoff - timedelta(days=16)
                    row.expires_at = row.created_at + timedelta(days=15)
                question = ChatMessage(
                    conversation_id=chat.id, position=1, role="user", content="Summarize PR #32",
                )
                answer = ChatMessage(
                    conversation_id=chat.id, position=2, role="assistant", content="Answer",
                )
                session.add_all([question, answer])
                await session.flush()
                run = AgentRun(
                    conversation_id=chat.id, user_message_id=question.id,
                    assistant_message_id=answer.id, status="completed",
                )
                session.add(run)
                await session.flush()
                session.add_all([
                    AgentRunStep(
                        run_id=run.id, agent_name="test", status="completed", duration_ms=1,
                    ),
                    ChatFeedback(
                        conversation_id=chat.id, user_id=self.user_id,
                        assistant_message_id=answer.id, rating=1,
                    ),
                    ChatMemorySummary(
                        conversation_id=chat.id, through_position=2, content="PR #32",
                    ),
                ])
            return chat.id, question.id, answer.id

    async def test_expired_chat_and_checkpoint_are_removed_but_active_chat_is_kept(self):
        old_id, old_question, old_answer = await self._chat(expired=True)
        active_id, active_question, active_answer = await self._chat(expired=False)
        async with open_chat_checkpointer() as saver:
            memory = ChatThreadMemory(saver)
            await memory.record_completed_turn(old_id, old_question, old_answer)
            await memory.record_completed_turn(active_id, active_question, active_answer)
            self.assertEqual(len(await memory.recent_turns(old_id)), 1)

            removed = await cleanup_expired_chats(
                self.sessions, saver, now=self.cutoff, batch_size=1,
            )
            self.assertEqual(removed, 1)
            self.assertEqual(await memory.recent_turns(old_id), [])
            self.assertEqual(len(await memory.recent_turns(active_id)), 1)
            self.assertEqual(await cleanup_expired_chats(
                self.sessions, saver, now=self.cutoff, batch_size=1,
            ), 0)

        async with self.sessions() as session:
            self.assertIsNone(await session.get(ChatConversation, old_id))
            self.assertIsNotNone(await session.get(ChatConversation, active_id))
            for model in (ChatMessage, AgentRun, ChatFeedback, ChatMemorySummary):
                count = await session.scalar(
                    select(func.count()).select_from(model).where(model.conversation_id == old_id)
                )
                self.assertEqual(count, 0, model.__name__)
            self.assertEqual(await session.scalar(
                select(func.count()).select_from(AgentRunStep)
            ), 1)
            event = (await session.scalars(select(AuditEvent).where(
                AuditEvent.conversation_id == old_id,
                AuditEvent.event_type == "chat_expired_deleted",
            ))).one()
            self.assertEqual(event.outcome, "success")

    async def test_checkpoint_failure_keeps_sql_chat_for_retry(self):
        old_id, _, _ = await self._chat(expired=True)
        failing_saver = AsyncMock()
        failing_saver.adelete_thread.side_effect = RuntimeError("test failure")
        removed = await cleanup_expired_chats(
            self.sessions, failing_saver, now=self.cutoff,
        )
        self.assertEqual(removed, 0)
        async with self.sessions() as session:
            self.assertIsNotNone(await session.get(ChatConversation, old_id))
        async with open_chat_checkpointer() as saver:
            self.assertEqual(await cleanup_expired_chats(
                self.sessions, saver, now=self.cutoff,
            ), 1)

    async def test_small_batches_traverse_equal_expiry_times(self):
        first_id, _, _ = await self._chat(expired=True)
        second_id, _, _ = await self._chat(expired=True)
        async with open_chat_checkpointer() as saver:
            self.assertEqual(await cleanup_expired_chats(
                self.sessions, saver, now=self.cutoff, batch_size=1,
            ), 2)
        async with self.sessions() as session:
            self.assertIsNone(await session.get(ChatConversation, first_id))
            self.assertIsNone(await session.get(ChatConversation, second_id))
