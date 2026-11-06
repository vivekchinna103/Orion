"""Exercise chat HTTP routes against PostgreSQL inside a rolled-back transaction.

Run from the repository root: python -m backend.scripts.verify_chat_api
No model requests are made. Existing chats and users are never modified.
"""

import asyncio
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.chat_api import get_chat_memory
from backend.chat_checkpoints import open_chat_checkpointer
from backend.chat_memory import ChatThreadMemory
from backend.db.session import create_database, get_db_session
from backend.local_chat_access import get_local_chat_user_id
from backend.main import app


async def verify() -> None:
    engine, _ = create_database()
    if engine.dialect.name != "postgresql":
        await engine.dispose()
        raise RuntimeError("This smoke test requires a PostgreSQL DATABASE_URL.")
    original_overrides = app.dependency_overrides.copy()
    test_user = uuid4()
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                async with open_chat_checkpointer() as saver:
                    memory = ChatThreadMemory(saver)

                    async def test_session():
                        async with AsyncSession(
                            bind=connection, expire_on_commit=False,
                            join_transaction_mode="create_savepoint",
                        ) as session:
                            yield session

                    app.dependency_overrides[get_db_session] = test_session
                    app.dependency_overrides[get_local_chat_user_id] = lambda: test_user
                    app.dependency_overrides[get_chat_memory] = lambda: memory
                    async with AsyncClient(
                        transport=ASGITransport(app=app), base_url="http://test",
                    ) as client:
                        created = await client.post("/api/v1/chats", json={
                            "repository_url": "https://github.com/fastapi/fastapi",
                        })
                        assert created.status_code == 201, created.text
                        chat_id = created.json()["id"]
                        path = f"/api/v1/chats/{chat_id}"
                        fetched = await client.get(path)
                        assert fetched.status_code == 200, fetched.text
                        listed = await client.get("/api/v1/chats")
                        assert listed.status_code == 200, listed.text
                        updated = await client.patch(path, json={"title": "Persistence smoke test", "is_pinned": True})
                        assert updated.status_code == 200, updated.text
                        assert updated.json()["is_pinned"] is True
                        deleted = await client.delete(path)
                        assert deleted.status_code == 204, deleted.text
                        missing = await client.get(path)
                        assert missing.status_code == 404, missing.text
                        print("postgres_chat_api=ok create=201 read=200 list=200 update=200 delete=204 deleted_read=404")
            finally:
                await transaction.rollback()
                print("test_database_changes=rolled_back")
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(verify())
