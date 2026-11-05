import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.chat_checkpoints import open_chat_checkpointer
from backend.chat_memory import ChatThreadMemory, MAX_RECENT_TURNS


class ChatMemoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_turns_are_bounded_isolated_and_survive_reopening(self):
        test_directory = Path(__file__).resolve().parents[1] / "data"
        with tempfile.NamedTemporaryFile(dir=test_directory, suffix=".sqlite3", delete=False) as temporary:
            database = Path(temporary.name)
        checkpoint = database.with_name(f"{database.stem}-checkpoints.sqlite3")
        first_chat, second_chat = uuid4(), uuid4()
        try:
            with patch.dict(os.environ, {"DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}"}):
                async with open_chat_checkpointer() as saver:
                    memory = ChatThreadMemory(saver)
                    turns = [(uuid4(), uuid4()) for _ in range(MAX_RECENT_TURNS + 2)]
                    for user_id, answer_id in turns:
                        await memory.record_completed_turn(first_chat, user_id, answer_id)
                    await memory.record_completed_turn(first_chat, *turns[-1])
                    await memory.record_completed_turn(second_chat, uuid4(), uuid4())

                async with open_chat_checkpointer() as saver:
                    memory = ChatThreadMemory(saver)
                    recent = await memory.recent_turns(first_chat)
                    self.assertEqual(len(recent), MAX_RECENT_TURNS)
                    self.assertEqual(recent[0]["user_message_id"], str(turns[-MAX_RECENT_TURNS][0]))
                    self.assertEqual(recent[-1]["assistant_message_id"], str(turns[-1][1]))
                    self.assertEqual(len(await memory.recent_turns(second_chat)), 1)
                    self.assertEqual(await memory.recent_turns(uuid4()), [])

                    parallel_turns = [(uuid4(), uuid4()), (uuid4(), uuid4())]
                    await asyncio.gather(*(
                        memory.record_completed_turn(first_chat, user_id, answer_id)
                        for user_id, answer_id in parallel_turns
                    ))
                    final_ids = {
                        item["assistant_message_id"]
                        for item in await memory.recent_turns(first_chat)
                    }
                    self.assertTrue({str(answer_id) for _, answer_id in parallel_turns} <= final_ids)
        finally:
            checkpoint.unlink(missing_ok=True)
            database.unlink(missing_ok=True)
