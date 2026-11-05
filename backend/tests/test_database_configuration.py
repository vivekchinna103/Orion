import os
import unittest
from unittest.mock import patch

from backend.db.session import (
    database_url,
    is_sqlite_database,
    migration_database_url,
    postgres_connection_url,
    sqlalchemy_async_url,
)


class DatabaseConfigurationTests(unittest.TestCase):
    def test_sqlite_remains_the_local_database(self):
        value = "sqlite+aiosqlite:///./data/local.sqlite3"
        with patch.dict(os.environ, {"DATABASE_URL": value}):
            self.assertEqual(database_url(), value)
            self.assertTrue(is_sqlite_database())
            self.assertEqual(sqlalchemy_async_url().drivername, "sqlite+aiosqlite")

    def test_neon_postgresql_url_is_normalized_without_losing_security_options(self):
        value = (
            "postgresql://orion:secret@sample.neon.tech/orion"
            "?sslmode=require&channel_binding=require"
        )
        with patch.dict(os.environ, {"DATABASE_URL": value}):
            sqlalchemy_url = sqlalchemy_async_url()
            self.assertEqual(sqlalchemy_url.drivername, "postgresql+psycopg")
            self.assertEqual(sqlalchemy_url.query["sslmode"], "require")
            self.assertEqual(sqlalchemy_url.query["channel_binding"], "require")
            checkpoint_url = postgres_connection_url()
            self.assertTrue(checkpoint_url.startswith("postgresql://orion:secret@"))
            self.assertIn("sslmode=require", checkpoint_url)

    def test_migrations_prefer_neons_direct_connection(self):
        pooled = "postgresql://orion:secret@sample-pooler.neon.tech/orion"
        direct = "postgresql://orion:secret@sample.neon.tech/orion"
        with patch.dict(os.environ, {
            "DATABASE_URL": pooled, "DATABASE_URL_UNPOOLED": direct,
        }):
            self.assertEqual(migration_database_url(), direct)

    def test_sqlite_override_never_uses_stale_neon_direct_url(self):
        sqlite = "sqlite+aiosqlite:///./data/test.sqlite3"
        direct = "postgresql://orion:secret@sample.neon.tech/orion"
        with patch.dict(os.environ, {
            "DATABASE_URL": sqlite, "DATABASE_URL_UNPOOLED": direct,
        }):
            self.assertEqual(migration_database_url(), sqlite)

    def test_in_memory_and_unrelated_database_types_are_rejected(self):
        for value in ("sqlite+aiosqlite:///:memory:", "mysql://host/orion"):
            with self.subTest(value=value), patch.dict(os.environ, {"DATABASE_URL": value}):
                with self.assertRaises(RuntimeError):
                    database_url()


if __name__ == "__main__":
    unittest.main()
