"""Small, thread-scoped pointers to completed chat turns.

The SQL transcript remains authoritative; checkpoints only remember which
completed turns are recent. No question, answer, tool output, or plan is copied
into LangGraph's checkpoint database.
"""

import asyncio
from typing import TypedDict
from uuid import UUID

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import START, StateGraph


MAX_RECENT_TURNS = 6


class TurnReference(TypedDict):
    user_message_id: str
    assistant_message_id: str


class ChatMemoryState(TypedDict):
    recent_turns: list[TurnReference]


class ChatThreadMemory:
    """One graph shared by all chats; each chat ID selects an isolated thread."""

    def __init__(self, checkpointer: AsyncSqliteSaver) -> None:
        self._checkpointer = checkpointer
        builder = StateGraph(ChatMemoryState)
        builder.add_node("retain_recent_turns", self._retain_recent_turns)
        builder.add_edge(START, "retain_recent_turns")
        self._graph = builder.compile(checkpointer=checkpointer)
        # Keep the read/append/write operation ordered within this app process.
        self._write_lock = asyncio.Lock()

    async def delete_thread(self, chat_id: UUID) -> None:
        """Remove every checkpoint/write for this chat, ordered with memory writes."""
        async with self._write_lock:
            await self._checkpointer.adelete_thread(str(chat_id))

    @staticmethod
    def _config(chat_id: UUID) -> dict:
        return {"configurable": {"thread_id": str(chat_id)}}

    @staticmethod
    def _retain_recent_turns(state: ChatMemoryState) -> ChatMemoryState:
        return {"recent_turns": state["recent_turns"][-MAX_RECENT_TURNS:]}

    async def recent_turns(self, chat_id: UUID) -> list[TurnReference]:
        snapshot = await self._graph.aget_state(self._config(chat_id))
        return list(snapshot.values.get("recent_turns", []))

    async def reconcile_completed_turns(
        self, chat_id: UUID, authoritative: list[TurnReference],
    ) -> bool:
        """Replace stale pointers with the latest SQL-completed turns.

        Returns whether a checkpoint write was necessary. The caller supplies
        only IDs selected from this chat's completed SQL runs.
        """
        desired = authoritative[-MAX_RECENT_TURNS:]
        async with self._write_lock:
            current = await self.recent_turns(chat_id)
            if current == desired:
                return False
            await self._graph.ainvoke(
                {"recent_turns": desired}, self._config(chat_id),
            )
            return True

    async def record_completed_turn(
        self, chat_id: UUID, user_message_id: UUID, assistant_message_id: UUID,
    ) -> None:
        turn = TurnReference(
            user_message_id=str(user_message_id), assistant_message_id=str(assistant_message_id),
        )
        async with self._write_lock:
            recent = await self.recent_turns(chat_id)
            if any(item["assistant_message_id"] == turn["assistant_message_id"] for item in recent):
                return
            await self._graph.ainvoke(
                {"recent_turns": [*recent, turn]}, self._config(chat_id),
            )
