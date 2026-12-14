"""Conversation memory: where chats are saved, whose they are, and how much the LLM sees.

LangGraph saves the messages after every step under a thread_id, so the next message in the same
conversation continues where it left off, even after a restart.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from sqlalchemy import make_url

from app.auth.deps import Caller
from app.config import get_settings

MAX_TURNS = 10  # customer messages (with everything that followed them) sent to the LLM

_INTERRUPTED = "ERROR: This call was interrupted, so its result is unknown. Look the order up again before retrying."


# --- whose conversation it is ------------------------------------------------------------


def conversation_config(caller: Caller, conversation_id: UUID) -> RunnableConfig:
    """The LangGraph config for one conversation.

    The owner comes from the verified token and is part of the thread_id, so knowing someone
    else's conversation_id only ever opens an empty conversation of your own. A guest gets a
    separate space from the customer who owns the order, because a guest has proved less.
    """
    owner = f"guest:{caller.guest_order}" if caller.is_guest else f"user:{caller.user.id}"
    return {"configurable": {"thread_id": f"{owner}:{conversation_id}"}}


# --- what the LLM sees ---------------------------------------------------------------------


def history_for_llm(messages: Sequence[AnyMessage]) -> list[AnyMessage]:
    """The last MAX_TURNS turns, in a form the LLM always accepts. The full chat stays saved.

    - Cuts only where a customer message starts, so a tool call is never separated from its result.
    - If a run died before a tool's result was saved, fills in an "interrupted" result: the LLM
      rejects unanswered tool calls, which would otherwise break the conversation for good.
    """
    turn_starts = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    recent = messages[turn_starts[-MAX_TURNS] :] if len(turn_starts) > MAX_TURNS else messages

    answered = {m.tool_call_id for m in recent if isinstance(m, ToolMessage)}
    history: list[AnyMessage] = []
    for message in recent:
        history.append(message)
        if isinstance(message, AIMessage):
            history.extend(
                ToolMessage(_INTERRUPTED, tool_call_id=call["id"], name=call["name"])
                for call in message.tool_calls
                if call["id"] not in answered
            )
    return history


# --- where it is saved -----------------------------------------------------------------------


class ThreadedPostgresSaver(PostgresSaver):
    """PostgresSaver for an async graph, running each database call in a worker thread.

    LangGraph's own AsyncPostgresSaver doesn't work on Windows: uvicorn uses the Proactor event
    loop there, which psycopg's async mode doesn't support. This works the same everywhere.
    """

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        found = await asyncio.to_thread(lambda: list(self.list(config, filter=filter, before=before, limit=limit)))
        for item in found:
            yield item

    async def aput(
        self, config: RunnableConfig, checkpoint: Checkpoint, metadata: CheckpointMetadata, new_versions: ChannelVersions
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self, config: RunnableConfig, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = ""
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)


@contextmanager
def open_checkpointer(database_url: str | None = None) -> Iterator[BaseCheckpointSaver]:
    """Open the conversation store once, for the app's lifetime.

    Postgres: saved next to the shop data, in LangGraph's own checkpoint* tables (created if missing).
    SQLite fallback: kept in memory only, so conversations are lost on restart.
    """
    url = make_url(database_url or get_settings().database_url)
    if url.get_backend_name() != "postgresql":
        yield InMemorySaver()
        return

    with ConnectionPool(
        url.set(drivername="postgresql").render_as_string(hide_password=False),
        min_size=1,
        max_size=2,  # the saver runs one query at a time
        check=ConnectionPool.check_connection,  # Neon closes idle connections; check before reuse
        # autocommit and dict_row are required by PostgresSaver; no prepared statements because of Neon's pooler
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
    ) as pool:
        saver = ThreadedPostgresSaver(pool)
        saver.setup()
        yield saver
