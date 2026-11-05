import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from backend.chat_api import get_chat_memory
from backend.chat_checkpoints import open_chat_checkpointer
from backend.chat_memory import ChatThreadMemory
from backend.chat_service import create_chat, delete_chat, get_chat, list_chats, send_chat_message, set_chat_pinned
from backend.db import (
    AgentRun, AgentRunProgress, AgentRunStep, AuditEvent, ChatConversation,
    ChatFeedback, ChatMemorySummary, ChatMessage, DatabaseBase,
)
from backend.db.session import create_database, get_db_session
from backend.errors import AppError
from backend.main import app
from backend.models import RoutedAgentAnswer
from backend.agents.planning_schema import PlanningDecision
from backend.repository_urls import ParsedRepositoryUrl


ROOT = Path(__file__).resolve().parents[2]


class ChatManagementTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="chat-management-", dir=ROOT / "data")
        self.path = Path(self.directory.name) / "application.sqlite3"
        self.user_id = uuid4()
        self.token = "chat-management-test-token-at-least-32-characters"
        self.environment = patch.dict(os.environ, {
            "DATABASE_URL": f"sqlite+aiosqlite:///{self.path.as_posix()}",
            "CHAT_LOCAL_MODE": "true", "CHAT_LOCAL_TOKEN": self.token,
            "CHAT_LOCAL_USER_ID": str(self.user_id),
        })
        self.environment.start()
        self.engine, self.sessions = create_database()
        async with self.engine.begin() as connection:
            await connection.run_sync(DatabaseBase.metadata.create_all)
        self.saver_context = open_chat_checkpointer()
        self.saver = await self.saver_context.__aenter__()
        self.memory = ChatThreadMemory(self.saver)

        async def session_dependency():
            async with self.sessions() as session:
                yield session

        app.dependency_overrides[get_db_session] = session_dependency
        app.dependency_overrides[get_chat_memory] = lambda: self.memory

    async def asyncTearDown(self):
        app.dependency_overrides.pop(get_db_session, None)
        app.dependency_overrides.pop(get_chat_memory, None)
        await self.saver_context.__aexit__(None, None, None)
        await self.engine.dispose()
        self.environment.stop()
        self.directory.cleanup()

    async def _chat(self, owner=None):
        async with self.sessions() as session:
            return await create_chat(
                session, owner or self.user_id,
                ParsedRepositoryUrl(owner="example", repository="repo"),
            )

    async def _seed(self, chat_id, *, running=False):
        async with self.sessions() as session:
            async with session.begin():
                question = ChatMessage(conversation_id=chat_id, position=1, role="user", content="Question")
                answer = ChatMessage(conversation_id=chat_id, position=2, role="assistant", content="Answer")
                session.add_all([question, answer])
                await session.flush()
                run = AgentRun(
                    conversation_id=chat_id, user_message_id=question.id,
                    assistant_message_id=None if running else answer.id,
                    status="running" if running else "completed",
                    started_at=datetime.now(timezone.utc),
                )
                session.add(run)
                await session.flush()
                session.add_all([
                    AgentRunProgress(run_id=run.id, stage="planning", status="completed"),
                    AgentRunStep(run_id=run.id, agent_name="test", status="completed", duration_ms=1),
                    ChatFeedback(conversation_id=chat_id, user_id=self.user_id, assistant_message_id=answer.id, rating=1),
                    ChatMemorySummary(conversation_id=chat_id, through_position=2, content="Summary"),
                ])
        await self.memory.record_completed_turn(chat_id, question.id, answer.id)

    async def test_delete_cascades_data_and_checkpoint_but_preserves_other_chat(self):
        deleted, kept = await self._chat(), await self._chat()
        await self._seed(deleted.id)
        await self._seed(kept.id)
        async with self.sessions() as session:
            await delete_chat(session, self.user_id, deleted.id, memory=self.memory)
        self.assertEqual(await self.memory.recent_turns(deleted.id), [])
        self.assertEqual(len(await self.memory.recent_turns(kept.id)), 1)
        async with self.sessions() as session:
            self.assertIsNone(await session.get(ChatConversation, deleted.id))
            self.assertIsNotNone(await session.get(ChatConversation, kept.id))
            for model in (ChatMessage, AgentRun, ChatFeedback, ChatMemorySummary):
                self.assertEqual(await session.scalar(select(func.count()).select_from(model).where(
                    model.conversation_id == deleted.id,
                )), 0)
            for model in (AgentRunProgress, AgentRunStep):
                self.assertEqual(await session.scalar(select(func.count()).select_from(model)), 1)
            audits = (await session.scalars(select(AuditEvent).where(
                AuditEvent.conversation_id == deleted.id,
            ))).all()
            self.assertEqual({row.event_type for row in audits}, {"chat_created", "chat_deleted"})

    async def test_other_user_cannot_delete_or_pin_or_erase_checkpoint(self):
        chat = await self._chat()
        await self._seed(chat.id)
        for action in ("delete", "pin"):
            async with self.sessions() as session:
                with self.assertRaises(AppError) as raised:
                    if action == "delete":
                        await delete_chat(session, uuid4(), chat.id, memory=self.memory)
                    else:
                        await set_chat_pinned(session, uuid4(), chat.id, True)
                self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(len(await self.memory.recent_turns(chat.id)), 1)

    async def test_active_answer_blocks_delete_without_changing_chat(self):
        chat = await self._chat()
        await self._seed(chat.id, running=True)
        async with self.sessions() as session:
            with self.assertRaises(AppError) as raised:
                await delete_chat(session, self.user_id, chat.id, memory=self.memory)
            self.assertEqual(raised.exception.status_code, 409)
            self.assertIsNotNone(await session.get(ChatConversation, chat.id))
        self.assertEqual(len(await self.memory.recent_turns(chat.id)), 1)

    async def test_stale_run_does_not_prevent_deletion(self):
        chat = await self._chat()
        await self._seed(chat.id, running=True)
        async with self.sessions() as session:
            async with session.begin():
                run = await session.scalar(select(AgentRun).where(AgentRun.conversation_id == chat.id))
                run.started_at = datetime.now(timezone.utc) - timedelta(hours=1)
            await delete_chat(session, self.user_id, chat.id, memory=self.memory)
        self.assertEqual(await self.memory.recent_turns(chat.id), [])

    async def test_checkpoint_failure_keeps_sql_data_and_allows_retry(self):
        chat = await self._chat()
        await self._seed(chat.id)
        failing_memory = AsyncMock()
        failing_memory.delete_thread.side_effect = RuntimeError("simulated checkpoint failure")
        async with self.sessions() as session:
            with self.assertRaises(AppError) as raised:
                await delete_chat(session, self.user_id, chat.id, memory=failing_memory)
            self.assertEqual(raised.exception.status_code, 503)
            self.assertIsNotNone(await session.get(ChatConversation, chat.id))
        async with self.sessions() as session:
            await delete_chat(session, self.user_id, chat.id, memory=self.memory)

    async def test_pins_persist_and_pagination_orders_pinned_before_recent(self):
        first, second, third = await self._chat(), await self._chat(), await self._chat()
        async with self.sessions() as session:
            updated = await set_chat_pinned(session, self.user_id, first.id, True)
            self.assertTrue(updated.is_pinned)
        async with self.sessions() as session:
            self.assertTrue((await get_chat(session, self.user_id, first.id)).is_pinned)
        ids, cursor = [], None
        for _ in range(3):
            async with self.sessions() as session:
                page, cursor = await list_chats(session, self.user_id, limit=1, cursor=cursor)
                ids.extend(chat.id for chat in page)
        self.assertEqual(ids, [first.id, third.id, second.id])
        self.assertIsNone(cursor)
        async with self.sessions() as session:
            await set_chat_pinned(session, self.user_id, first.id, True)
            unpinned = await set_chat_pinned(session, self.user_id, first.id, False)
            self.assertFalse(unpinned.is_pinned)
            events = (await session.scalars(select(AuditEvent).where(
                AuditEvent.event_type.in_(["chat_pinned", "chat_unpinned"]),
            ))).all()
            self.assertEqual(len(events), 2)

    async def test_http_delete_is_authenticated_empty_and_removed_chat_is_unavailable(self):
        chat = await self._chat()
        headers = {"X-Local-Chat-Token": self.token}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            denied = await client.delete(f"/api/v1/chats/{chat.id}")
            self.assertEqual(denied.status_code, 401)
            deleted = await client.delete(f"/api/v1/chats/{chat.id}", headers=headers)
            self.assertEqual(deleted.status_code, 204)
            self.assertEqual(deleted.content, b"")
            for suffix in ("", "/messages", "/progress"):
                response = await client.get(f"/api/v1/chats/{chat.id}{suffix}", headers=headers)
                self.assertEqual(response.status_code, 404)
            repeated = await client.delete(f"/api/v1/chats/{chat.id}", headers=headers)
            self.assertEqual(repeated.status_code, 404)

    async def test_http_pin_validates_boolean_and_persists_without_extending_expiry(self):
        chat = await self._chat()
        headers = {"X-Local-Chat-Token": self.token}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for payload in ({"is_pinned": "false"}, {"is_pinned": True, "unknown_field": "other"}):
                bad = await client.patch(f"/api/v1/chats/{chat.id}", headers=headers, json=payload)
                self.assertEqual(bad.status_code, 422)
            pinned = await client.patch(f"/api/v1/chats/{chat.id}", headers=headers, json={"is_pinned": True})
            self.assertEqual(pinned.status_code, 200)
            self.assertTrue(pinned.json()["is_pinned"])
            self.assertEqual(datetime.fromisoformat(pinned.json()["expires_at"].replace("Z", "+00:00")), chat.expires_at)

    async def test_chat_rename_persists_and_can_be_combined_with_pin(self):
        chat = await self._chat()
        headers = {"X-Local-Chat-Token": self.token}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            renamed = await client.patch(f"/api/v1/chats/{chat.id}", headers=headers, json={"title": "  Bug investigation  "})
            self.assertEqual(renamed.status_code, 200, renamed.text)
            self.assertEqual(renamed.json()["title"], "Bug investigation")
            self.assertEqual(renamed.json()["repository_url"], chat.repository_url)
            self.assertFalse(renamed.json()["is_pinned"])
            self.assertEqual(datetime.fromisoformat(renamed.json()["expires_at"].replace("Z", "+00:00")), chat.expires_at)
            repeated = await client.patch(f"/api/v1/chats/{chat.id}", headers=headers, json={"title": "Bug investigation"})
            self.assertEqual(repeated.status_code, 200)
            reopened = await client.get(f"/api/v1/chats/{chat.id}", headers=headers)
            self.assertEqual(reopened.json()["title"], "Bug investigation")
            listed = await client.get("/api/v1/chats", headers=headers)
            self.assertEqual(listed.json()["chats"][0]["title"], "Bug investigation")
            combined = await client.patch(f"/api/v1/chats/{chat.id}", headers=headers, json={"title": "Pinned analysis", "is_pinned": True})
            self.assertEqual(combined.status_code, 200, combined.text)
            self.assertEqual(combined.json()["title"], "Pinned analysis")
            self.assertTrue(combined.json()["is_pinned"])
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(AuditEvent).where(
                AuditEvent.event_type == "chat_renamed",
            )), 2)

    async def test_rename_rejects_invalid_titles_and_inaccessible_chats(self):
        own = await self._chat()
        foreign = await self._chat(owner=uuid4())
        headers = {"X-Local-Chat-Token": self.token}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for payload in ({}, {"title": ""}, {"title": "   "}, {"title": "x" * 161}, {"title": None}, {"title": 123}, {"is_pinned": None}):
                bad = await client.patch(f"/api/v1/chats/{own.id}", headers=headers, json=payload)
                self.assertEqual(bad.status_code, 422, (payload, bad.text))
            for chat_id in (foreign.id, uuid4()):
                denied = await client.patch(f"/api/v1/chats/{chat_id}", headers=headers, json={"title": "Changed"})
                self.assertEqual(denied.status_code, 404)
            unauthorized = await client.patch(f"/api/v1/chats/{own.id}", json={"title": "Changed"})
            self.assertEqual(unauthorized.status_code, 401)
        async with self.sessions() as session:
            async with session.begin():
                expired = await session.get(ChatConversation, own.id)
                expired.created_at = datetime.now(timezone.utc) - timedelta(days=16)
                expired.expires_at = expired.created_at + timedelta(days=15)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            expired = await client.patch(f"/api/v1/chats/{own.id}", headers=headers, json={"title": "Changed"})
            self.assertEqual(expired.status_code, 404)

    async def test_delete_after_answer_commit_cannot_recreate_checkpoint(self):
        from backend.chat_service import _lock_sqlite_writer

        chat = await self._chat()
        checkpoint_pending = asyncio.Event()
        deletion_finished = asyncio.Event()
        writer_calls = 0
        sender = None

        class FakeWorkflow:
            def __init__(self, repository):
                pass

            async def answer(self, question):
                return RoutedAgentAnswer(
                    answer="Saved answer", tool_calls=[], status="clarification_required",
                    planning=PlanningDecision(outcome="clarify", tasks=[], message="Which PR?"),
                )

        async def controlled_writer(session):
            nonlocal writer_calls
            if asyncio.current_task() is sender:
                writer_calls += 1
                if writer_calls == 3:
                    checkpoint_pending.set()
                    await deletion_finished.wait()
            await _lock_sqlite_writer(session)

        with patch("backend.chat_service.RepositoryWorkflow", FakeWorkflow), patch(
            "backend.chat_service._lock_sqlite_writer", controlled_writer,
        ):
            async with self.sessions() as send_session:
                sender = asyncio.create_task(send_chat_message(
                    send_session, self.user_id, chat.id, "Question", memory=self.memory,
                ))
                try:
                    await asyncio.wait_for(checkpoint_pending.wait(), timeout=5)
                    async with self.sessions() as delete_session:
                        await delete_chat(delete_session, self.user_id, chat.id, memory=self.memory)
                    deletion_finished.set()
                    answer = await sender
                finally:
                    deletion_finished.set()
                    if not sender.done():
                        sender.cancel()
                        await asyncio.gather(sender, return_exceptions=True)
        self.assertEqual(answer.assistant_message.content, "Saved answer")
        self.assertEqual(await self.memory.recent_turns(chat.id), [])


class ChatPinMigrationTests(unittest.TestCase):
    def test_upgrade_preserves_existing_chat_and_defaults_it_to_unpinned(self):
        with tempfile.TemporaryDirectory(prefix="chat-pin-migration-", dir=ROOT / "data") as directory:
            path = Path(directory) / "application.sqlite3"
            config = Config(str(ROOT / "alembic.ini"))
            config.set_main_option("script_location", str(ROOT / "backend/db/migrations"))
            with patch.dict(os.environ, {"DATABASE_URL": f"sqlite+aiosqlite:///{path.as_posix()}"}):
                command.upgrade(config, "20261030_01")
                with closing(sqlite3.connect(path)) as connection, connection:
                    connection.execute("INSERT INTO app_users (id) VALUES (?)", ("1" * 32,))
                    connection.execute("INSERT INTO github_repositories (id,owner,name,full_name_key,url) VALUES (?,?,?,?,?)", ("2" * 32, "example", "repo", "example/repo", "https://github.com/example/repo"))
                    connection.execute("INSERT INTO chat_conversations (id,user_id,repository_id,created_at,expires_at) VALUES (?,?,?,?,?)", ("3" * 32, "1" * 32, "2" * 32, "2026-11-01", "2026-11-16"))
                command.upgrade(config, "head")
                with closing(sqlite3.connect(path)) as connection:
                    self.assertEqual(connection.execute("SELECT is_pinned FROM chat_conversations").fetchall(), [(0,)])
                    self.assertEqual(connection.execute("SELECT version_num FROM alembic_version").fetchone()[0], "20261101_01")


if __name__ == "__main__":
    unittest.main()
