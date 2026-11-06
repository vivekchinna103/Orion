import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from backend.chat_service import _lock_sqlite_writer


class WriterLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_sqlite_acquires_write_lock(self):
        session = Mock()
        session.get_bind.return_value = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
        session.execute = AsyncMock()
        await _lock_sqlite_writer(session)
        self.assertEqual(str(session.execute.await_args.args[0]), "BEGIN IMMEDIATE")

    async def test_postgres_does_not_execute_sqlite_transaction_command(self):
        session = Mock()
        session.get_bind.return_value = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
        session.execute = AsyncMock()
        await _lock_sqlite_writer(session)
        session.execute.assert_not_awaited()
