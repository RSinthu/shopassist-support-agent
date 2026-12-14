"""Conversation memory: continuing a chat, keeping customers apart, and what the LLM is shown."""

from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent.graph import AgentContext, build_graph
from app.agent.memory import MAX_TURNS, conversation_config, history_for_llm, open_checkpointer
from app.auth.deps import Caller
from app.db.models import User
from tests.fakes import ScriptedModel, tool_call

SNEHA, ARUN = Caller(User(id=5)), Caller(User(id=2))
SNEHA_AS_GUEST = Caller(User(id=5), guest_order="ORD1004")
CONTEXT = AgentContext(token="secret-token")


class StubTools:
    """Stands in for MCPTools; memory doesn't depend on what the tools do."""

    fail = False

    async def specs(self):
        return []

    async def call(self, name, arguments, token):
        if self.fail:
            raise ConnectionError("MCP server is down")
        return "ok"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def agent(*replies, tools=None):
    model = ScriptedModel(messages=iter(replies))
    return model, build_graph(model, tools or StubTools(), InMemorySaver())


async def say(graph, text, caller, conversation_id):
    return await graph.ainvoke(
        {"messages": [HumanMessage(text)]}, conversation_config(caller, conversation_id), context=CONTEXT
    )


def shown(model) -> list[str]:
    """What the LLM saw on its last call, without the system prompt."""
    return [m.content for m in model.seen[-1][1:]]


# --- continuing a conversation ---------------------------------------------------------------


@pytest.mark.anyio
async def test_next_message_continues_the_conversation(anyio_backend):
    model, graph = agent(AIMessage("Shall I cancel ORD1003?"), AIMessage("Done."))
    chat = uuid4()
    await say(graph, "Cancel ORD1003", SNEHA, chat)
    await say(graph, "Yes", SNEHA, chat)
    assert shown(model) == ["Cancel ORD1003", "Shall I cancel ORD1003?", "Yes"]


@pytest.mark.anyio
@pytest.mark.parametrize("other", [ARUN, SNEHA_AS_GUEST])
async def test_same_conversation_id_never_opens_someone_elses_chat(anyio_backend, other):
    model, graph = agent(AIMessage("Hi Sneha"), AIMessage("Hi"))
    chat = uuid4()
    await say(graph, "my private question", SNEHA, chat)
    await say(graph, "hello", other, chat)
    assert shown(model) == ["hello"]


@pytest.mark.anyio
async def test_token_is_never_saved(anyio_backend):
    _, graph = agent(tool_call("get_my_orders"), AIMessage("Here they are."))
    chat = uuid4()
    await say(graph, "my orders", SNEHA, chat)
    saved = [item async for item in graph.checkpointer.alist(conversation_config(SNEHA, chat))]
    assert saved
    assert "secret-token" not in str(saved)


# --- what the LLM is shown ---------------------------------------------------------------------


def test_only_recent_turns_are_sent_and_tool_results_stay_with_their_call():
    messages = []
    for i in range(MAX_TURNS + 3):
        call = AIMessage("", tool_calls=[{"name": "get_order", "args": {}, "id": f"c{i}"}])
        messages += [HumanMessage(f"question {i}"), call, ToolMessage("result", tool_call_id=f"c{i}"), AIMessage(f"answer {i}")]
    history = history_for_llm(messages)
    assert history == messages[3 * 4 :]  # the 3 oldest turns are left out, whole


@pytest.mark.anyio
async def test_full_chat_stays_saved_when_the_llm_sees_less(anyio_backend):
    turns = MAX_TURNS + 2
    model, graph = agent(*[AIMessage(f"answer {i}") for i in range(turns)])
    chat = uuid4()
    for i in range(turns):
        result = await say(graph, f"question {i}", SNEHA, chat)
    assert len(result["messages"]) == turns * 2
    assert shown(model)[0] == "question 2"


@pytest.mark.anyio
async def test_conversation_survives_a_crash_in_the_middle_of_a_tool_call(anyio_backend):
    tools = StubTools()
    model, graph = agent(tool_call("cancel_order", order_number="ORD1003"), AIMessage("Let me check again."), tools=tools)
    chat = uuid4()
    tools.fail = True
    with pytest.raises(ConnectionError):
        await say(graph, "Cancel ORD1003", SNEHA, chat)

    await say(graph, "Did it work?", SNEHA, chat)
    _, question, call, result, follow_up = model.seen[-1]
    assert isinstance(result, ToolMessage) and result.tool_call_id == call.tool_calls[0]["id"]
    assert "result is unknown" in result.content
    assert (question.content, follow_up.content) == ("Cancel ORD1003", "Did it work?")


# --- where it is saved -------------------------------------------------------------------------


def test_sqlite_fallback_keeps_conversations_in_memory():
    with open_checkpointer("sqlite://") as saver:
        assert isinstance(saver, InMemorySaver)
