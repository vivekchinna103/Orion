import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langgraph.graph import START, StateGraph

from backend.chat_checkpoints import checkpoint_path, open_chat_checkpointer


class ChatCheckpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_thread_survives_reopening_and_is_isolated(self):
        test_directory = Path(__file__).resolve().parents[1] / "data"
        with tempfile.NamedTemporaryFile(dir=test_directory, suffix=".sqlite3", delete=False) as temporary:
            database = Path(temporary.name)
        expected = database.with_name(f"{database.stem}-checkpoints.sqlite3")
        try:
            with patch.dict(os.environ, {"DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}"}):
                self.assertEqual(checkpoint_path(), expected)

                graph_builder = StateGraph(dict)
                graph_builder.add_node("record", lambda state: state)
                graph_builder.add_edge(START, "record")
                first_thread = {"configurable": {"thread_id": "chat-1"}}
                second_thread = {"configurable": {"thread_id": "chat-2"}}

                async with open_chat_checkpointer() as saver:
                    graph = graph_builder.compile(checkpointer=saver)
                    await graph.ainvoke({"subject": "PR #32"}, first_thread)

                self.assertTrue(expected.is_file())
                async with open_chat_checkpointer() as saver:
                    graph = graph_builder.compile(checkpointer=saver)
                    self.assertEqual((await graph.aget_state(first_thread)).values["subject"], "PR #32")
                    self.assertEqual((await graph.aget_state(second_thread)).values, {})
        finally:
            expected.unlink(missing_ok=True)
            database.unlink(missing_ok=True)
