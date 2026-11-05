import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.chat_compaction import prepare_context
from backend.chat_context import ChatTurn
from backend.chat_service import create_chat
from backend.db import AgentRun, ChatMemorySummary, ChatMessage, DatabaseBase
from backend.repository_urls import ParsedRepositoryUrl


class ChatCompactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(DatabaseBase.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.user_id = uuid4()
        async with self.sessions() as session:
            self.chat = await create_chat(
                session, self.user_id,
                ParsedRepositoryUrl(owner="FastAPI", repository="fastapi"),
            )

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def _add_turns(self, count):
        async with self.sessions() as session:
            async with session.begin():
                for index in range(1, count + 1):
                    question = ChatMessage(
                        conversation_id=self.chat.id, position=2 * index - 1,
                        role="user", content=f"Discuss PR #{index}",
                    )
                    answer = ChatMessage(
                        conversation_id=self.chat.id, position=2 * index,
                        role="assistant", content=f"Response about PR #{index}",
                    )
                    session.add_all([question, answer])
                    await session.flush()
                    session.add(AgentRun(
                        conversation_id=self.chat.id, user_message_id=question.id,
                        assistant_message_id=answer.id, status="completed",
                    ))

    @staticmethod
    def _recent(count):
        return [ChatTurn(
            question=f"Discuss PR #{index}", answer=f"Response about PR #{index}",
            answer_position=2 * index,
        ) for index in range(count - 3, count + 1)]

    async def test_old_turns_are_retained_until_compaction_threshold(self):
        await self._add_turns(7)
        with patch("backend.chat_compaction.create_model_for_role") as model_factory:
            async with self.sessions() as session:
                prepared = await prepare_context(session, self.chat.id, self._recent(7))
        self.assertIsNone(prepared.summary)
        self.assertEqual(len(prepared.turns), 7)
        model_factory.assert_not_called()

    async def test_compaction_saves_only_older_context_in_this_chat(self):
        await self._add_turns(8)
        model = Mock()
        model.with_structured_output.return_value.ainvoke = AsyncMock(
            return_value={"parsed": {"summary": "Earlier chat discussed PR #1 through PR #4."},
                          "raw": None, "parsing_error": None},
        )
        with patch("backend.chat_compaction.create_model_for_role", return_value=model):
            async with self.sessions() as session:
                prepared = await prepare_context(session, self.chat.id, self._recent(8))
                saved = await session.get(ChatMemorySummary, self.chat.id)
        self.assertEqual(saved.through_position, 8)
        self.assertIn("PR #1", prepared.summary)
        self.assertEqual([turn.answer_position for turn in prepared.turns], [10, 12, 14, 16])
        model.with_structured_output.return_value.ainvoke.assert_awaited_once()

    async def test_invented_reference_is_not_saved(self):
        await self._add_turns(8)
        model = Mock()
        model.with_structured_output.return_value.ainvoke = AsyncMock(
            return_value={"parsed": {"summary": "Earlier chat discussed PR #999."},
                          "raw": None, "parsing_error": None},
        )
        with patch("backend.chat_compaction.create_model_for_role", return_value=model):
            async with self.sessions() as session:
                prepared = await prepare_context(session, self.chat.id, self._recent(8))
                saved = await session.get(ChatMemorySummary, self.chat.id)
        self.assertIsNone(saved)
        self.assertIsNone(prepared.summary)
        self.assertEqual(len(prepared.turns), 7)
