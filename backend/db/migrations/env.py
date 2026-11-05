"""Alembic environment; DATABASE_URL is read without writing credentials to config."""

from alembic import context
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import make_url

from backend.db import DatabaseBase
from backend.db.session import migration_database_url

target_metadata = DatabaseBase.metadata


def migration_url():
    url = make_url(migration_database_url())
    if url.drivername == "sqlite+aiosqlite":
        return url.set(drivername="sqlite+pysqlite")
    return url.set(drivername="postgresql+psycopg")


def run_migrations_offline() -> None:
    is_sqlite = migration_url().drivername == "sqlite+pysqlite"
    context.configure(
        url=migration_url(), target_metadata=target_metadata,
        literal_binds=True, compare_type=True, render_as_batch=is_sqlite,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(migration_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            is_sqlite = connection.dialect.name == "sqlite"
            context.configure(
                connection=connection, target_metadata=target_metadata,
                compare_type=True, render_as_batch=is_sqlite,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
