import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from backend.chat_feedback import save_message_feedback
from backend.chat_service import create_chat, delete_chat, list_messages
from backend.db import AuditEvent, ChatConversation, ChatFeedback, ChatMessage, DatabaseBase
from backend.db.session import create_database, get_db_session
from backend.main import app
from backend.repository_urls import ParsedRepositoryUrl


ROOT = Path(__file__).resolve().parents[2]


class ChatFeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        with tempfile.NamedTemporaryFile(prefix="feedback-test-", suffix=".sqlite3", dir=ROOT / "data", delete=False) as file:
            self.path = Path(file.name)
        self.user_id = uuid4()
        self.token = "feedback-test-local-token-at-least-32-characters"
        self.environment = patch.dict(os.environ, {
            "DATABASE_URL": f"sqlite+aiosqlite:///{self.path.as_posix()}",
            "CHAT_LOCAL_MODE": "true", "CHAT_LOCAL_TOKEN": self.token,
            "CHAT_LOCAL_USER_ID": str(self.user_id),
        })
        self.environment.start()
        self.engine, self.sessions = create_database()
        async with self.engine.begin() as connection:
            await connection.run_sync(DatabaseBase.metadata.create_all)

        async def session_dependency():
            async with self.sessions() as session:
                yield session

        app.dependency_overrides[get_db_session] = session_dependency
        self.chat_id, self.question_id, self.answer_id = await self._chat(self.user_id)
        self.base = f"/api/v1/chats/{self.chat_id}/messages/{self.answer_id}/feedback"
        self.headers = {"X-Local-Chat-Token": self.token}
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()
        app.dependency_overrides.pop(get_db_session, None)
        await self.engine.dispose()
        self.environment.stop()
        self.path.unlink(missing_ok=True)

    async def _chat(self, owner):
        async with self.sessions() as session:
            chat = await create_chat(session, owner, ParsedRepositoryUrl(owner="example", repository="repo"))
            async with session.begin():
                question = ChatMessage(conversation_id=chat.id, position=1, role="user", content="Question")
                answer = ChatMessage(conversation_id=chat.id, position=2, role="assistant", content="Answer")
                session.add_all([question, answer])
                await session.flush()
            return chat.id, question.id, answer.id

    async def test_save_repeat_and_change_rating_keep_one_row_and_creation_time(self):
        first = await self.client.put(self.base, headers=self.headers, json={"rating": 1})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["rating"], 1)
        self.assertEqual(first.json()["assistant_message_id"], str(self.answer_id))
        repeated = await self.client.put(self.base, headers=self.headers, json={"rating": 1})
        self.assertEqual(repeated.json(), first.json())
        changed = await self.client.put(self.base, headers=self.headers, json={"rating": -1})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["rating"], -1)
        self.assertEqual(changed.json()["created_at"], first.json()["created_at"])
        self.assertGreaterEqual(changed.json()["updated_at"], first.json()["updated_at"])
        async with self.sessions() as session:
            rows = (await session.scalars(select(ChatFeedback))).all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].rating, -1)
            self.assertEqual(rows[0].conversation_id, self.chat_id)
            audits = (await session.scalars(select(AuditEvent).where(AuditEvent.event_type == "chat_feedback_saved"))).all()
            self.assertEqual([x.outcome for x in audits], ["positive", "negative"])

    async def test_history_restores_rating_and_preserves_message_pagination(self):
        await self.client.put(self.base, headers=self.headers, json={"rating": -1})
        first = await self.client.get(f"/api/v1/chats/{self.chat_id}/messages?limit=1", headers=self.headers)
        self.assertEqual(first.status_code, 200)
        self.assertIsNone(first.json()["messages"][0]["feedback_rating"])
        self.assertEqual(first.json()["next_cursor"], 1)
        second = await self.client.get(f"/api/v1/chats/{self.chat_id}/messages?limit=1&cursor=1", headers=self.headers)
        self.assertEqual(second.json()["messages"][0]["feedback_rating"], -1)
        self.assertIsNone(second.json()["next_cursor"])
        async with self.sessions() as session:
            reopened = await list_messages(session, self.user_id, self.chat_id, limit=50, cursor=None)
            self.assertEqual(reopened.messages[-1].feedback_rating, -1)

    async def test_remove_is_idempotent_and_history_returns_unrated(self):
        await self.client.put(self.base, headers=self.headers, json={"rating": 1})
        for _ in range(2):
            response = await self.client.delete(self.base, headers=self.headers)
            self.assertEqual(response.status_code, 204, response.text)
            self.assertEqual(response.content, b"")
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(ChatFeedback)), 0)
            history = await list_messages(session, self.user_id, self.chat_id, limit=50, cursor=None)
            self.assertIsNone(history.messages[-1].feedback_rating)

    async def test_only_owned_chat_assistant_messages_accept_feedback(self):
        own_other_chat, _, other_answer = await self._chat(self.user_id)
        foreign_chat, _, foreign_answer = await self._chat(uuid4())
        cases = [
            (self.chat_id, self.question_id, 422),
            (self.chat_id, uuid4(), 404),
            (self.chat_id, other_answer, 404),
            (foreign_chat, foreign_answer, 404),
            (uuid4(), self.answer_id, 404),
            (own_other_chat, self.answer_id, 404),
        ]
        for chat, message, status in cases:
            url = f"/api/v1/chats/{chat}/messages/{message}/feedback"
            for method in ("put", "delete"):
                options = {"headers": self.headers}
                if method == "put": options["json"] = {"rating": 1}
                response = await getattr(self.client, method)(url, **options)
                self.assertEqual(response.status_code, status, (method, response.text))
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(ChatFeedback)), 0)

    async def test_invalid_ratings_and_extra_fields_are_rejected(self):
        for payload in [{"rating": x} for x in (0, 2, -2, True, False, 1.0, "1", None)] + [{}, {"rating": 1, "user_id": str(uuid4())}]:
            response = await self.client.put(self.base, headers=self.headers, json=payload)
            self.assertEqual(response.status_code, 422, (payload, response.text))

    async def test_authentication_is_required_for_save_and_remove(self):
        self.assertEqual((await self.client.put(self.base, json={"rating": 1})).status_code, 401)
        self.assertEqual((await self.client.delete(self.base)).status_code, 401)

    async def test_expired_chats_reject_feedback_without_changing_existing_rating(self):
        await self.client.put(self.base, headers=self.headers, json={"rating": 1})
        async with self.sessions() as session:
            async with session.begin():
                chat = await session.get(ChatConversation, self.chat_id)
                chat.created_at = datetime.now(timezone.utc) - timedelta(days=16)
                chat.expires_at = chat.created_at + timedelta(days=15)
        self.assertEqual((await self.client.put(self.base, headers=self.headers, json={"rating": -1})).status_code, 404)
        self.assertEqual((await self.client.delete(self.base, headers=self.headers)).status_code, 404)
        async with self.sessions() as session:
            self.assertEqual((await session.scalar(select(ChatFeedback))).rating, 1)

    async def test_concurrent_submissions_do_not_create_duplicate_feedback(self):
        async def save(rating):
            async with self.sessions() as session:
                return await save_message_feedback(session, self.user_id, self.chat_id, self.answer_id, rating)
        responses = await asyncio.gather(save(1), save(-1), save(1))
        self.assertEqual(len(responses), 3)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(ChatFeedback)), 1)

    async def test_deleting_chat_cascades_feedback_and_future_feedback_returns_404(self):
        await self.client.put(self.base, headers=self.headers, json={"rating": 1})
        async with self.sessions() as session:
            await delete_chat(session, self.user_id, self.chat_id, memory=AsyncMock())
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(ChatFeedback)), 0)
        response = await self.client.put(self.base, headers=self.headers, json={"rating": 1})
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
