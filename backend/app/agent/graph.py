"""LangGraph graph definition.

one support agent in a loop

    START -> agent --(tool calls?)--> tools -> agent -> ... -> END

- "agent" asks the LLM for the next move: a reply to the customer, or tool calls.
- "tools" runs those calls on the MCP server as the customer.
The customer's token travels in the run's context, never in the messages, so it is never sent
to the LLM and never saved with the conversation.
With a checkpointer (see memory.py) the messages are saved after every step, so a conversation
continues across requests.
"""

from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from app.agent.mcp_tools import MCPTools
from app.agent.memory import history_for_llm
from app.agent.prompts import SUPPORT_AGENT
from app.config import get_settings


@dataclass(frozen=True)
class AgentContext:
    token: str | None  # the customer's (or guest's) access token, passed to every MCP call


def build_graph(
    model: BaseChatModel, tools: MCPTools, checkpointer: BaseCheckpointSaver | None = None
) -> CompiledStateGraph:
    async def agent(state: MessagesState) -> dict:
        llm = model.bind_tools(await tools.specs())
        reply = await llm.ainvoke([SystemMessage(SUPPORT_AGENT), *history_for_llm(state["messages"])])
        return {"messages": [reply]}

    async def run_tools(state: MessagesState, runtime: Runtime[AgentContext]) -> dict:
        last = state["messages"][-1]
        assert isinstance(last, AIMessage)
        results = []
        for call in last.tool_calls:
            output = await tools.call(call["name"], call["args"], runtime.context.token)
            results.append(ToolMessage(output, tool_call_id=call["id"], name=call["name"]))
        return {"messages": results}

    def next_step(state: MessagesState) -> str:
        last = state["messages"][-1]
        return "tools" if isinstance(last, AIMessage) and last.tool_calls else END

    graph = StateGraph(MessagesState, context_schema=AgentContext)
    graph.add_node("agent", agent)
    graph.add_node("tools", run_tools)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", next_step, ["tools", END])
    graph.add_edge("tools", "agent")
    return graph.compile(checkpointer=checkpointer)


def default_graph(checkpointer: BaseCheckpointSaver) -> CompiledStateGraph:
    """The real agent: OpenAI model from settings + this app's MCP server + saved conversations."""
    settings = get_settings()
    if settings.openai_api_key is None:
        raise RuntimeError("OPENAI_API_KEY is not set")
    model = ChatOpenAI(model=settings.llm_model, api_key=settings.openai_api_key, temperature=0.5)
    return build_graph(model, MCPTools(settings.mcp_url), checkpointer)
