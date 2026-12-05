"""FastAPI entry point. Run with: uv run fastapi dev app/main.py"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import auth, orders
from app.mcp_server.server import mcp_http_app
from app.schemas import HealthResponse


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    async with mcp_http_app.lifespan():
        yield


app = FastAPI(
    title="ShopAssist API",
    version="0.1.0",
    description="Multi-agent e-commerce customer support backend.",
    lifespan=lifespan,
)

app.include_router(auth.router)
app.include_router(orders.router)

# MCP endpoint for the AI agent (JSON-RPC over HTTP), next to the REST API in the same app.
app.add_route("/mcp", mcp_http_app, methods=["GET", "POST", "DELETE"], include_in_schema=False)


@app.get("/health", response_model=HealthResponse, tags=["system"])
def health() -> HealthResponse:
    return HealthResponse(status="ok")
