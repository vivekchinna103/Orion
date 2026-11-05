"""Long sequential API conversation using real SQL/checkpoints, no external calls."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from backend.agents.context_resolver import ContextResolution
from backend.agents.planning_schema import PlannedTask, PlanningDecision
from backend.chat_checkpoints import open_chat_checkpointer
from backend.chat_memory import ChatThreadMemory
from backend.db import ChatMemorySummary, DatabaseBase
from backend.db.session import create_database
from backend.main import app
from backend.models import RoutedAgentAnswer
from evals.chat_sequence import run_sequence


class _Workflow:
    def __init__(self, repository):
        self.repository = repository

    async def answer(self, question):
        return RoutedAgentAnswer(
            answer=f"Verified answer for: {question}",
            tool_calls=[], status="answered",
            planning=PlanningDecision(
                outcome="plan", message=None,
                tasks=[PlannedTask(
                    id="t1", agent="code_changes_analyst", objective=question,
                    reasoning_tier="easy", depends_on=[],
                )],
            ),
        )


class _Resolver:
    def __init__(self, *args, **kwargs):
        pass

    async def resolve(self, question, turns, repository, *, summary=None):
        if question.startswith("Return to the first pull request"):
            if not summary or "PR #32" not in summary:
                raise AssertionError("The early PR was lost from compacted memory.")
            return ContextResolution(
                outcome="resolved", question="Which tests did PR #32 add?",
            )
        return ContextResolution(outcome="standalone", question=question)


class _Compactor:
    def __init__(self):
        self.calls = 0

    def with_structured_output(self, *args, **kwargs):
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        if "PR #32" not in messages[-1].content:
            raise AssertionError("The previous summary was not carried forward.")
        return {
            "parsed": {"summary": "Earlier chat discussed PR #32."},
            "raw": None, "parsing_error": None,
        }


class LongChatSequenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_50_sequential_questions_preserve_early_context(self):
        directory = Path(__file__).resolve().parents[1] / "data"
        with tempfile.NamedTemporaryFile(dir=directory, suffix=".sqlite3", delete=False) as temporary:
            database_path = Path(temporary.name)
        checkpoint_path = database_path.with_name(
            f"{database_path.stem}-checkpoints.sqlite3"
        )
        token = "long-chat-test-token-with-enough-length"
        environment = {
            "DATABASE_URL": f"sqlite+aiosqlite:///{database_path.as_posix()}",
            "CHAT_LOCAL_MODE": "true", "CHAT_LOCAL_TOKEN": token,
            "CHAT_LOCAL_USER_ID": str(uuid4()),
        }
        compactor = _Compactor()
        questions = [
            "Summarize PR #32.",
            "Which files did PR #32 change?",
            "Which tests did PR #32 add?",
            "Who opened PR #32?",
            *(f"Analyze PR #47, aspect {index}." for index in range(1, 46)),
            "Return to the first pull request: which tests did it add?",
        ]
        self.assertEqual(len(questions), 50)
        engine = None
        try:
            with patch.dict(os.environ, environment):
                engine, sessions = create_database()
                async with engine.begin() as connection:
                    await connection.run_sync(DatabaseBase.metadata.create_all)
                async with open_chat_checkpointer() as saver:
                    memory = ChatThreadMemory(saver)
                    app.state.db_session_factory = sessions
                    app.state.chat_memory = memory
                    try:
                        with patch("backend.chat_service.RepositoryWorkflow", _Workflow), patch(
                            "backend.chat_service.ContextResolver", _Resolver,
                        ), patch(
                            "backend.chat_compaction.create_model_for_role",
                            return_value=compactor,
                        ), patch("builtins.print"):
                            async with httpx.AsyncClient(
                                transport=httpx.ASGITransport(app=app),
                                base_url="http://localhost",
                                headers={"X-Local-Chat-Token": token},
                            ) as client:
                                chat_id = await run_sequence(
                                    client, "https://github.com/FastAPI/fastapi", questions,
                                )
                                response = await client.get(
                                    f"/api/v1/chats/{chat_id}/messages?limit=100"
                                )
                        self.assertEqual(response.status_code, 200)
                        messages = response.json()["messages"]
                        self.assertEqual(len(messages), 100)
                        self.assertEqual(messages[-2]["content"], questions[-1])
                        self.assertIn("PR #32", messages[-1]["content"])
                        self.assertEqual(len(await memory.recent_turns(chat_id)), 6)
                        async with sessions() as session:
                            summary = await session.get(ChatMemorySummary, chat_id)
                        self.assertIsNotNone(summary)
                        self.assertIn("PR #32", summary.content)
                        self.assertEqual(summary.through_position, 88)
                        self.assertGreaterEqual(compactor.calls, 11)
                    finally:
                        app.state.db_session_factory = None
                        app.state.chat_memory = None
        finally:
            if engine is not None:
                await engine.dispose()
            for path in (
                database_path, checkpoint_path,
                checkpoint_path.with_name(checkpoint_path.name + "-wal"),
                checkpoint_path.with_name(checkpoint_path.name + "-shm"),
            ):
                path.unlink(missing_ok=True)
