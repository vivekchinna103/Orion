import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from sqlalchemy import text

from .agent_api import agent_router
from .api import repository_router
from .chat_api import chat_router
from .chat_checkpoints import open_chat_checkpointer
from .chat_memory import ChatThreadMemory
from .chat_retention import run_chat_retention_loop
from .db.session import create_database
from .errors import AppError, app_error_handler
from .local_chat_access import local_chat_enabled
from .logging_config import configure_logging, log_request, logger


@asynccontextmanager
async def lifespan(application: FastAPI):
    if not local_chat_enabled():
        yield
        return
    engine, session_factory = create_database()
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        async with open_chat_checkpointer() as checkpointer:
            application.state.db_session_factory = session_factory
            application.state.chat_memory = ChatThreadMemory(checkpointer)
            retention_task = asyncio.create_task(
                run_chat_retention_loop(session_factory, checkpointer),
                name="chat-retention",
            )
            logger.info("database.connected")
            logger.info("chat.checkpointer_connected")
            try:
                yield
            finally:
                retention_task.cancel()
                with suppress(asyncio.CancelledError):
                    await retention_task
                application.state.chat_memory = None
                application.state.db_session_factory = None
                logger.info("chat.checkpointer_disconnected")
    finally:
        await engine.dispose()
        logger.info("database.disconnected")

app = FastAPI(title="RepoPilot", lifespan=lifespan)
configure_logging()
app.middleware("http")(log_request)
app.add_exception_handler(AppError, app_error_handler)
app.include_router(repository_router)
app.include_router(agent_router)
app.include_router(chat_router)


@app.get("/health", status_code=200)
def health_check() -> dict[str, str]:
    return {"status": "healthy"}
