import unittest
import asyncio
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy import select, text
from httpx import ASGITransport, AsyncClient

from backend.chat_service import create_chat, get_chat, list_chats, list_messages, send_chat_message
from backend.chat_api import get_chat_memory
from backend.chat_checkpoints import open_chat_checkpointer
from backend.chat_context import load_recent_context
from backend.chat_memory import ChatThreadMemory
from backend.db import AgentRun, ChatMessage, DatabaseBase
from backend.db.session import create_database, get_db_session
from backend.errors import AppError
from backend.main import app
from backend.models import RoutedAgentAnswer
from backend.agents.planning_schema import PlanningDecision
from backend.agents.context_resolver import ContextResolution
from backend.repository_urls import ParsedRepositoryUrl


class _FakeWorkflow:
    def __init__(self, repository):
        self.repository = repository

    async def answer(self, question):
        return RoutedAgentAnswer(
            answer="Which PR do you mean?", tool_calls=[],
            planning=PlanningDecision(outcome="clarify", tasks=[], message="Which PR?"),
            status="clarification_required",
        )


class _FailingWorkflow:
    def __init__(self, repository):
        pass

    async def answer(self, question):
        raise RuntimeError("simulated model failure")


class ChatServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(DatabaseBase.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.user_id = uuid4()
        self.repository = ParsedRepositoryUrl(owner="FastAPI", repository="fastapi")

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_create_list_and_reopen_are_scoped_and_expire_from_creation(self):
        async with self.sessions() as session:
            chat = await create_chat(session, self.user_id, self.repository)
        self.assertEqual(chat.expires_at - chat.created_at, timedelta(days=15))

        async with self.sessions() as session:
            chats, cursor = await list_chats(session, self.user_id, limit=20, cursor=None)
            self.assertEqual([item.id for item in chats], [chat.id])
            self.assertIsNotNone(chats[0].created_at.tzinfo)
            self.assertIsNone(cursor)
            self.assertEqual((await get_chat(session, self.user_id, chat.id)).repository_url, chat.repository_url)

        async with self.sessions() as session:
            with self.assertRaises(AppError) as denied:
                await get_chat(session, uuid4(), chat.id)
            self.assertEqual(denied.exception.status_code, 404)

    async def test_chat_list_uses_cursor_without_repeating_items(self):
        async with self.sessions() as session:
            first = await create_chat(session, self.user_id, self.repository)
        async with self.sessions() as session:
            second = await create_chat(session, self.user_id, self.repository)
        async with self.sessions() as session:
            page_one, cursor = await list_chats(session, self.user_id, limit=1, cursor=None)
        self.assertEqual([chat.id for chat in page_one], [second.id])
        self.assertIsNotNone(cursor)
        async with self.sessions() as session:
            page_two, next_cursor = await list_chats(
                session, self.user_id, limit=1, cursor=cursor
            )
        self.assertEqual([chat.id for chat in page_two], [first.id])
        self.assertIsNone(next_cursor)

    async def test_question_and_final_answer_are_saved_without_agent_payloads(self):
        async with self.sessions() as session:
            chat = await create_chat(session, self.user_id, self.repository)
        with patch("backend.chat_service.RepositoryWorkflow", _FakeWorkflow):
            async with self.sessions() as session:
                response = await send_chat_message(session, self.user_id, chat.id, "Summarize PR #32")
        self.assertEqual(response.user_message.position, 1)
        self.assertEqual(response.assistant_message.position, 2)
        self.assertEqual(response.result.status, "clarification_required")

        async with self.sessions() as session:
            history = await list_messages(session, self.user_id, chat.id, limit=50, cursor=None)
        self.assertEqual([message.role for message in history.messages], ["user", "assistant"])
        self.assertEqual([message.content for message in history.messages], [
            "Summarize PR #32", "Which PR do you mean?",
        ])
        self.assertIsNone(history.next_cursor)

    async def test_response_deadline_returns_and_persists_safe_fallback(self):
        async with self.sessions() as session:
            chat = await create_chat(session, self.user_id, self.repository)
        cancelled = asyncio.Event()

        class SlowWorkflow:
            def __init__(self, repository, **options):
                pass

            async def answer(self, question):
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

        with patch("backend.chat_service.RepositoryWorkflow", SlowWorkflow), patch(
            "backend.chat_service.RESPONSE_DEADLINE_SECONDS", 0.01,
        ):
            async with self.sessions() as session:
                response = await send_chat_message(
                    session, self.user_id, chat.id, "Broad investigation",
                )

        self.assertEqual(response.result.status, "not_available")
        self.assertEqual(response.result.planning.outcome, "unavailable")
        self.assertIn("taking longer than expected", response.assistant_message.content)
        await asyncio.wait_for(cancelled.wait(), timeout=1)
        async with self.sessions() as session:
            messages = (await session.scalars(select(ChatMessage))).all()
            runs = (await session.scalars(select(AgentRun))).all()
        self.assertEqual([message.role for message in messages], ["user", "assistant"])
        self.assertEqual(runs[0].status, "completed")
        self.assertEqual(runs[0].answer_status, "not_available")

    async def test_chat_api_requires_local_token_and_persists_history(self):
        async def test_session():
            async with self.sessions() as session:
                yield session

        token = "a-local-only-test-token-with-enough-length"
        app.dependency_overrides[get_db_session] = test_session
        recorded_turns = []

        class MemoryRecorder:
            async def reconcile_completed_turns(self, chat_id, references):
                return False

            async def record_completed_turn(self, chat_id, user_message_id, assistant_message_id):
                recorded_turns.append((chat_id, user_message_id, assistant_message_id))

        app.dependency_overrides[get_chat_memory] = lambda: MemoryRecorder()
        environment = {
            "CHAT_LOCAL_MODE": "true", "CHAT_LOCAL_TOKEN": token,
            "CHAT_LOCAL_USER_ID": str(self.user_id),
        }
        try:
            with patch.dict(os.environ, environment), patch(
                "backend.chat_service.RepositoryWorkflow", _FakeWorkflow
            ):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                    denied = await client.get("/api/v1/chats")
                    self.assertEqual(denied.status_code, 401)
                    headers = {"X-Local-Chat-Token": token}
                    created = await client.post(
                        "/api/v1/chats", headers=headers,
                        json={"repository_url": "https://github.com/FastAPI/fastapi"},
                    )
                    self.assertEqual(created.status_code, 201, created.text)
                    chat_id = created.json()["id"]
                    answer = await client.post(
                        f"/api/v1/chats/{chat_id}/messages", headers=headers,
                        json={"question": "Summarize PR #32"},
                    )
                    self.assertEqual(answer.status_code, 200, answer.text)
                    messages = await client.get(
                        f"/api/v1/chats/{chat_id}/messages", headers=headers,
                    )
                    self.assertEqual(messages.status_code, 200, messages.text)
                    self.assertEqual(len(messages.json()["messages"]), 2)
                    self.assertEqual(len(recorded_turns), 1)
                    self.assertEqual(str(recorded_turns[0][0]), chat_id)
        finally:
            app.dependency_overrides.pop(get_db_session, None)
            app.dependency_overrides.pop(get_chat_memory, None)

    async def test_failed_answer_keeps_question_and_marks_run_failed(self):
        async with self.sessions() as session:
            chat = await create_chat(session, self.user_id, self.repository)
        recorded_turns = []

        class MemoryRecorder:
            async def reconcile_completed_turns(self, chat_id, references):
                return False

            async def record_completed_turn(self, *ids):
                recorded_turns.append(ids)

        with patch("backend.chat_service.RepositoryWorkflow", _FailingWorkflow):
            async with self.sessions() as session:
                with self.assertRaises(RuntimeError):
                    await send_chat_message(
                        session, self.user_id, chat.id, "Question", memory=MemoryRecorder(),
                    )
        async with self.sessions() as session:
            messages = (await session.scalars(select(ChatMessage))).all()
            runs = (await session.scalars(select(AgentRun))).all()
        self.assertEqual([message.role for message in messages], ["user"])
        self.assertEqual([run.status for run in runs], ["failed"])
        self.assertEqual(recorded_turns, [])

    async def test_ambiguous_followup_uses_sql_fallback_and_skips_workers(self):
        async with self.sessions() as session:
            chat = await create_chat(session, self.user_id, self.repository)
        workflow_questions = []

        class Workflow(_FakeWorkflow):
            async def answer(self, question):
                workflow_questions.append(question)
                return await super().answer(question)

        class EmptyMemory:
            async def reconcile_completed_turns(self, chat_id, references):
                return False

            async def record_completed_turn(self, *ids):
                pass

        class Resolver:
            async def resolve(self, question, turns, repository):
                self_test.assertEqual(turns[-1].question, "Compare PR #32 and PR #33")
                return ContextResolution(
                    outcome="clarify", message="Do you mean PR #32 or PR #33?",
                )

        self_test = self
        with patch("backend.chat_service.RepositoryWorkflow", Workflow), patch(
            "backend.chat_service.ContextResolver", Resolver,
        ):
            async with self.sessions() as session:
                await send_chat_message(
                    session, self.user_id, chat.id, "Compare PR #32 and PR #33",
                    memory=EmptyMemory(),
                )
                response = await send_chat_message(
                    session, self.user_id, chat.id, "Did it fix the bug?",
                    memory=EmptyMemory(),
                )
        self.assertEqual(workflow_questions, ["Compare PR #32 and PR #33"])
        self.assertEqual(response.result.status, "clarification_required")
        self.assertEqual(response.assistant_message.content, "Do you mean PR #32 or PR #33?")

    async def test_stale_nonempty_checkpoint_is_repaired_from_sql(self):
        async with self.sessions() as session:
            chat = await create_chat(session, self.user_id, self.repository)

        test_directory = Path(__file__).resolve().parents[1] / "data"
        with tempfile.NamedTemporaryFile(dir=test_directory, suffix=".sqlite3", delete=False) as temporary:
            database_path = Path(temporary.name)
        checkpoint_path = database_path.with_name(f"{database_path.stem}-checkpoints.sqlite3")
        try:
            with patch.dict(os.environ, {
                "DATABASE_URL": f"sqlite+aiosqlite:///{database_path.as_posix()}",
            }), patch("backend.chat_service.RepositoryWorkflow", _FakeWorkflow):
                async with open_chat_checkpointer() as saver:
                    memory = ChatThreadMemory(saver)
                    async with self.sessions() as session:
                        await send_chat_message(
                            session, self.user_id, chat.id, "Summarize PR #32", memory=memory,
                        )
                        first = await memory.recent_turns(chat.id)
                        await send_chat_message(
                            session, self.user_id, chat.id, "Summarize PR #33", memory=memory,
                        )
                        self.assertEqual(len(await memory.recent_turns(chat.id)), 2)

                        # Simulate a missed write: a non-empty checkpoint has
                        # lost its latest completed turn.
                        await memory.reconcile_completed_turns(chat.id, first)
                        async with session.begin():
                            context = await load_recent_context(session, chat.id, memory)
                        self.assertEqual([turn.question for turn in context], [
                            "Summarize PR #32", "Summarize PR #33",
                        ])
                        self.assertEqual(len(await memory.recent_turns(chat.id)), 2)

                        # A phantom pointer must also be discarded.
                        await memory.record_completed_turn(chat.id, uuid4(), uuid4())
                        async with session.begin():
                            await load_recent_context(session, chat.id, memory)
                        self.assertEqual(len(await memory.recent_turns(chat.id)), 2)
        finally:
            checkpoint_path.unlink(missing_ok=True)
            database_path.unlink(missing_ok=True)

    async def test_configured_sqlite_connections_enforce_foreign_keys(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as temporary:
            database_path = Path(temporary.name)
        try:
            url = f"sqlite+aiosqlite:///{database_path.as_posix()}"
            with patch.dict(os.environ, {"DATABASE_URL": url}):
                engine, _ = create_database()
            try:
                async with engine.connect() as connection:
                    self.assertEqual(await connection.scalar(text("PRAGMA foreign_keys")), 1)
            finally:
                await engine.dispose()
        finally:
            database_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
