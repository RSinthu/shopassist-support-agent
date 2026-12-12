"""The support agent graph. Uses a scripted fake LLM (no OpenAI calls) and the real MCP server,
running in-process, so tool calls go through the same HTTP + token checks as in production."""

from contextlib import nullcontext

import httpx2
import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import Field
from sqlalchemy import select

from app.agent.graph import AgentContext, build_graph
from app.agent.mcp_tools import MCPTools
from app.auth.security import create_access_token
from app.db.models import User
from app.main import app
from app.mcp_server import server
from app.mcp_server.server import mcp_http_app
from scripts.seed import seed

MCP_URL = "http://localhost:8000/mcp"  # the MCP SDK only accepts localhost Host headers


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def tokens(db, monkeypatch):
    seed(db)
    monkeypatch.setattr(server, "session_factory", lambda: nullcontext(db))
    return {u.email.split("@")[0]: create_access_token(u.id, u.role) for u in db.scalars(select(User))}


@pytest.fixture
async def tools(tokens):
    """MCPTools wired straight into the FastAPI app (no network), with the MCP app running."""
    def in_process(headers: dict[str, str]) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers)

    async with mcp_http_app.lifespan():
        yield MCPTools(MCP_URL, http_client_factory=in_process)


class ScriptedModel(GenericFakeChatModel):
    """Replies with the given messages in order, and remembers what it was shown."""

    bound_tools: list = Field(default_factory=list)
    seen: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.bound_tools = list(tools)
        return self

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def tool_call(name: str, **args) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"call_{name}"}])


# --- the MCP connection -------------------------------------------------------------------


@pytest.mark.anyio
async def test_tool_specs_come_from_the_mcp_server(tools):
    names = [s["function"]["name"] for s in await tools.specs()]
    assert names == ["get_my_orders", "get_order", "check_eligibility", "cancel_order", "request_return", "request_refund"]


@pytest.mark.anyio
async def test_tool_calls_run_as_the_given_customer(tools, tokens):
    assert "Smart Watch" in await tools.call("get_order", {"order_number": "ORD1004"}, tokens["sneha"])
    assert (await tools.call("get_order", {"order_number": "ORD1004"}, tokens["arun"])).startswith("ERROR: ")
    assert "Not signed in" in await tools.call("get_order", {"order_number": "ORD1004"}, None)


# --- the agent loop -------------------------------------------------------------------------


@pytest.mark.anyio
async def test_agent_looks_up_the_order_then_answers(tools, tokens):
    model = ScriptedModel(messages=iter([tool_call("get_order", order_number="ORD1004"), AIMessage("It was delivered.")]))
    result = await build_graph(model, tools).ainvoke(
        {"messages": [HumanMessage("Where is ORD1004?")]}, context=AgentContext(token=tokens["sneha"])
    )

    kinds = [type(m).__name__ for m in result["messages"]]
    assert kinds == ["HumanMessage", "AIMessage", "ToolMessage", "AIMessage"]
    tool_result = result["messages"][2]
    assert isinstance(tool_result, ToolMessage) and '"status": "delivered"' in tool_result.content
    assert result["messages"][-1].content == "It was delivered."

    # The model got the system prompt and the MCP tools, and the token never reached it.
    first_prompt = model.seen[0]
    assert isinstance(first_prompt[0], SystemMessage)
    assert len(model.bound_tools) == 6
    assert all(tokens["sneha"] not in str(m.content) for prompt in model.seen for m in prompt)


@pytest.mark.anyio
async def test_agent_cannot_reach_another_customers_order(tools, tokens):
    model = ScriptedModel(messages=iter([tool_call("get_order", order_number="ORD1004"), AIMessage("Not found.")]))
    result = await build_graph(model, tools).ainvoke(
        {"messages": [HumanMessage("Show me ORD1004")]}, context=AgentContext(token=tokens["arun"])  # Sneha's order
    )
    assert result["messages"][2].content.startswith("ERROR: ")


@pytest.mark.anyio
async def test_plain_answer_needs_no_tools(tools, tokens):
    model = ScriptedModel(messages=iter([AIMessage("Hi! How can I help?")]))
    result = await build_graph(model, tools).ainvoke({"messages": [HumanMessage("hello")]}, context=AgentContext(token=None))
    assert [type(m).__name__ for m in result["messages"]] == ["HumanMessage", "AIMessage"]
