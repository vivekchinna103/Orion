"""One async database engine per app lifespan and one session per request."""

import os
from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from ..config import load_backend_env
from ..errors import AppError
from ..logging_config import logger


def database_url() -> str:
    load_backend_env()
    value = os.getenv("DATABASE_URL")
    if not value:
        raise RuntimeError("DATABASE_URL must be configured for chat history.")
    try:
        url = make_url(value)
    except ArgumentError as error:
        raise RuntimeError("DATABASE_URL is invalid.") from error
    if url.drivername != "sqlite+aiosqlite" or not url.database or url.database == ":memory:":
        raise RuntimeError("DATABASE_URL must point to a persistent sqlite+aiosqlite file.")
    return value


def create_database() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(database_url(), pool_pre_ping=True)

    @event.listens_for(engine.sync_engine, "connect")
    def configure_sqlite(connection, _record):
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
        finally:
            cursor.close()

    logger.info("database.engine_created")
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory = getattr(request.app.state, "db_session_factory", None)
    if factory is None:
        raise AppError("Chat history is not configured.", status_code=503)
    async with factory() as session:
        yield session
