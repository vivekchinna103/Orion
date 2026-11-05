import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from backend.main import app
from backend.chat_checkpoints import open_chat_checkpointer
from backend.chat_memory import ChatThreadMemory
from backend.models import RoutedAgentAnswer
from backend.agents.planning_schema import PlanningDecision
from backend.agents.context_resolver import ContextResolution


class _FakeWorkflow:
    seen_questions = []

    def __init__(self, repository, **_options):
        pass

    async def answer(self, question):
        self.seen_questions.append(question)
        return RoutedAgentAnswer(
            answer="PR #32 changes one database column.", tool_calls=[],
            planning=PlanningDecision(outcome="clarify", tasks=[], message="Which PR?"),
            status="clarification_required",
        )


class _FakeContextResolver:
    async def resolve(self, question, turns, repository):
        assert question == "Which tests did it add?"
        assert turns[-1].question == "Summarize PR #32"
        return ContextResolution(outcome="resolved", question="Which tests did PR #32 add?")


class SQLiteMigrationTests(unittest.TestCase):
    def test_initial_migration_creates_tables_and_partial_running_index(self):
        test_directory = Path(__file__).resolve().parents[1] / "data"
        with tempfile.NamedTemporaryFile(dir=test_directory, suffix=".sqlite3", delete=False) as temporary:
            database_path = Path(temporary.name)
        checkpoint_path = database_path.with_name(f"{database_path.stem}-checkpoints.sqlite3")
        try:
            project_root = Path(__file__).resolve().parents[2]
            config = Config(str(project_root / "alembic.ini"))
            config.set_main_option("script_location", str(project_root / "backend/db/migrations"))
            url = f"sqlite+aiosqlite:///{database_path.as_posix()}"
            token = "sqlite-local-test-token-with-enough-length"
            environment = {
                "DATABASE_URL": url, "CHAT_LOCAL_MODE": "true",
                "CHAT_LOCAL_TOKEN": token,
                "CHAT_LOCAL_USER_ID": "00000000-0000-4000-8000-000000000001",
            }
            with patch.dict(os.environ, environment):
                _FakeWorkflow.seen_questions.clear()
                command.upgrade(config, "head")
                with TestClient(app) as client:
                    created = client.post(
                        "/api/v1/chats", headers={"X-Local-Chat-Token": token},
                        json={"repository_url": "https://github.com/FastAPI/fastapi"},
                    )
                    self.assertEqual(created.status_code, 201, created.text)
                    listed = client.get(
                        "/api/v1/chats", headers={"X-Local-Chat-Token": token},
                    )
                    self.assertEqual(listed.status_code, 200, listed.text)
                    self.assertEqual(len(listed.json()["chats"]), 1)
                    chat_id = created.json()["id"]
                    with patch("backend.chat_service.RepositoryWorkflow", _FakeWorkflow):
                        answered = client.post(
                            f"/api/v1/chats/{chat_id}/messages",
                            headers={"X-Local-Chat-Token": token},
                            json={"question": "Summarize PR #32"},
                        )
                    self.assertEqual(answered.status_code, 200, answered.text)

                async def read_checkpoint():
                    async with open_chat_checkpointer() as saver:
                        memory = ChatThreadMemory(saver)
                        return (await memory.recent_turns(UUID(chat_id)),
                                await memory.recent_turns(uuid4()))

                recent, unrelated = asyncio.run(read_checkpoint())
                self.assertEqual(recent, [{
                    "user_message_id": answered.json()["user_message"]["id"],
                    "assistant_message_id": answered.json()["assistant_message"]["id"],
                }])
                self.assertEqual(unrelated, [])

                # A second app lifespan reopens the same chat and checkpoint.
                with patch("backend.chat_service.RepositoryWorkflow", _FakeWorkflow), patch(
                    "backend.chat_service.ContextResolver", _FakeContextResolver,
                ), TestClient(app) as client:
                    followup = client.post(
                        f"/api/v1/chats/{chat_id}/messages",
                        headers={"X-Local-Chat-Token": token},
                        json={"question": "Which tests did it add?"},
                    )
                    self.assertEqual(followup.status_code, 200, followup.text)
                    self.assertEqual(followup.json()["user_message"]["content"], "Which tests did it add?")
                self.assertEqual(_FakeWorkflow.seen_questions, [
                    "Summarize PR #32", "Which tests did PR #32 add?",
                ])

            with closing(sqlite3.connect(database_path)) as connection:
                tables = {
                    row[0] for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                index_sql = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE name='uq_agent_runs_one_running_per_chat'"
                ).fetchone()[0]
                version = connection.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            self.assertIn("chat_conversations", tables)
            self.assertIn("chat_messages", tables)
            self.assertIn("chat_memory_summaries", tables)
            self.assertIn("agent_runs", tables)
            self.assertIn("WHERE status = 'running'", index_sql)
            self.assertEqual(version, "20261101_01")
        finally:
            checkpoint_path.unlink(missing_ok=True)
            database_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
