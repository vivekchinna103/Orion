"""Persistent LangGraph checkpoints for repository-bound chat threads."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from sqlalchemy.engine import make_url

from .db.session import database_url


def checkpoint_path() -> Path:
    """Keep LangGraph-managed tables beside, but separate from, app tables."""
    database_file = Path(make_url(database_url()).database).resolve()
    return database_file.with_name(f"{database_file.stem}-checkpoints.sqlite3")


@asynccontextmanager
async def open_chat_checkpointer() -> AsyncIterator[AsyncSqliteSaver]:
    """Keep the SQLite connection alive for the whole graph lifespan."""
    async with aiosqlite.connect(checkpoint_path()) as connection:
        # Explicitly restrict checkpoint deserialization to built-in safe types.
        serializer = JsonPlusSerializer(allowed_msgpack_modules=None)
        saver = AsyncSqliteSaver(connection, serde=serializer)
        # Thread deletion does not initialize tables itself. Set them up before
        # the retention task may run against a newly created checkpoint file.
        await saver.setup()
        yield saver
