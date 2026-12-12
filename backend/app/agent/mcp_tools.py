"""The agent's connection to the MCP server.

The agent never touches the database: every order lookup or change is an MCP tool call over HTTP,
sent with the customer's own bearer token, so the server applies the same identity, ownership and
business-rule checks as it does for any other client.
"""

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

HttpClientFactory = Callable[[dict[str, str]], httpx2.AsyncClient]


def _default_http_client(headers: dict[str, str]) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(headers=headers, timeout=30)


class MCPTools:
    def __init__(self, url: str, http_client_factory: HttpClientFactory = _default_http_client):
        self._url = url
        self._http_client_factory = http_client_factory  # tests pass one that talks to the app in-process
        self._specs: list[dict[str, Any]] | None = None

    async def specs(self) -> list[dict[str, Any]]:
        """Tool definitions in the OpenAI function-calling format. Fetched once: they're the same for everyone."""
        if self._specs is None:
            async with self._connect({}) as client:
                tools = (await client.list_tools()).tools
            self._specs = [
                {"type": "function", "function": {"name": t.name, "description": t.description or "", "parameters": t.input_schema}}
                for t in tools
            ]
        return self._specs

    async def call(self, name: str, arguments: dict[str, Any], token: str | None) -> str:
        """Run one tool as the given customer and return the result as text for the model."""
        async with self._connect({"Authorization": f"Bearer {token}"} if token else {}) as client:
            result = await client.call_tool(name, arguments)
        text = " ".join(c.text for c in result.content if hasattr(c, "text"))
        if result.is_error:
            return f"ERROR: {text}"
        return json.dumps(result.structured_content) if result.structured_content is not None else text

    @asynccontextmanager
    async def _connect(self, headers: dict[str, str]) -> AsyncIterator[Client]:
        # The server is stateless, so a short connection per call is enough.
        async with self._http_client_factory(headers) as http:
            async with Client(streamable_http_client(self._url, http_client=http)) as client:
                yield client
