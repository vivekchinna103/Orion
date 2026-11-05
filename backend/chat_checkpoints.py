"""Persistent LangGraph checkpoints for repository-bound chat threads."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from sqlalchemy.engine import make_url

from .db.session import database_url, is_sqlite_database, postgres_connection_url


ChatCheckpointer = AsyncSqliteSaver | AsyncPostgresSaver


def checkpoint_path() -> Path:
    """Keep LangGraph-managed tables beside, but separate from, app tables."""
    database_file = Path(make_url(database_url()).database).resolve()
    return database_file.with_name(f"{database_file.stem}-checkpoints.sqlite3")


@asynccontextmanager
async def open_chat_checkpointer() -> AsyncIterator[ChatCheckpointer]:
    """Open the checkpointer matching the application's configured database."""
    # Explicitly restrict checkpoint deserialization to built-in safe types.
    serializer = JsonPlusSerializer(allowed_msgpack_modules=None)
    if is_sqlite_database():
        async with aiosqlite.connect(checkpoint_path()) as connection:
            saver = AsyncSqliteSaver(connection, serde=serializer)
            await saver.setup()
            yield saver
        return

    async with AsyncPostgresSaver.from_conn_string(
        postgres_connection_url(), serde=serializer,
    ) as saver:
        await saver.setup()
        yield saver
