"""One async database engine per app lifespan and one session per request."""

import os
from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy import event
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from ..config import load_backend_env
from ..errors import AppError
from ..logging_config import logger


SQLITE_DRIVER = "sqlite+aiosqlite"
POSTGRES_DRIVERS = {"postgres", "postgresql", "postgresql+asyncpg", "postgresql+psycopg"}


def _validated_database_url(value: str | None, variable_name: str) -> str:
    if not value:
        raise RuntimeError(f"{variable_name} must be configured for chat history.")
    try:
        url = make_url(value)
    except ArgumentError as error:
        raise RuntimeError(f"{variable_name} is invalid.") from error
    if not url.database or url.database == ":memory:":
        raise RuntimeError(f"{variable_name} must point to a persistent database.")
    if url.drivername not in {SQLITE_DRIVER, *POSTGRES_DRIVERS}:
        raise RuntimeError(
            f"{variable_name} must use sqlite+aiosqlite or PostgreSQL."
        )
    return value


def database_url() -> str:
    """Return the pooled application URL without logging credentials."""
    load_backend_env()
    return _validated_database_url(os.getenv("DATABASE_URL"), "DATABASE_URL")


def migration_database_url() -> str:
    """Prefer Neon's direct URL for Alembic schema operations."""
    load_backend_env()
    application_value = os.getenv("DATABASE_URL")
    application_url = make_url(
        _validated_database_url(application_value, "DATABASE_URL")
    )
    direct_value = os.getenv("DATABASE_URL_UNPOOLED")
    # A developer or test may explicitly override DATABASE_URL with SQLite
    # while .env.local still contains Neon's direct URL. Never cross databases.
    value = (
        direct_value or application_value
        if application_url.drivername in POSTGRES_DRIVERS
        else application_value
    )
    return _validated_database_url(value, "DATABASE_URL_UNPOOLED")


def parsed_database_url() -> URL:
    return make_url(database_url())


def is_sqlite_database() -> bool:
    return parsed_database_url().drivername == SQLITE_DRIVER


def sqlalchemy_async_url() -> URL:
    """Normalize provider URLs such as postgresql:// for SQLAlchemy asyncio."""
    url = parsed_database_url()
    if url.drivername in POSTGRES_DRIVERS:
        # Psycopg supports async SQLAlchemy engines and Neon's standard URL
        # parameters, so one driver serves both app data and checkpoints.
        return url.set(drivername="postgresql+psycopg")
    return url


def postgres_connection_url() -> str:
    """Return a Psycopg-compatible URL for LangGraph's PostgreSQL saver."""
    url = parsed_database_url()
    if url.drivername not in POSTGRES_DRIVERS:
        raise RuntimeError("A PostgreSQL DATABASE_URL is required.")
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def create_database() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    url = sqlalchemy_async_url()
    engine = create_async_engine(url, pool_pre_ping=True)

    if url.drivername == SQLITE_DRIVER:
        @event.listens_for(engine.sync_engine, "connect")
        def configure_sqlite(connection, _record):
            cursor = connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=5000")
            finally:
                cursor.close()

    logger.info("database.engine_created", extra={
        "fields": {"backend": "sqlite" if url.drivername == SQLITE_DRIVER else "postgresql"},
    })
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory = getattr(request.app.state, "db_session_factory", None)
    if factory is None:
        raise AppError("Chat history is not configured.", status_code=503)
    async with factory() as session:
        yield session
