"""MCP server: the tools the AI agent uses to look up orders, served over HTTP at /mcp.

Like the REST routes, every tool is a thin wrapper around app.services:
- Who is calling comes only from the "Authorization: Bearer <token>" header, never from the
  tool arguments, so the model can't be talked into looking up someone else's orders.
- Ownership checks and business rules are the same functions the REST API uses.
- A problem the model should read and explain (order not found, not signed in) is raised as
  ToolError; anything unexpected reaches the model only as a generic error.

"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractContextManager, asynccontextmanager
from typing import Annotated, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth.deps import Caller, resolve_caller
from app.db.database import SessionLocal
from app.db.models import Order, RequestType
from app.schemas import ActionOut, EligibilityOut, OrderOut
from app.services import support_requests
from app.services.orders import get_order as find_order
from app.services.orders import list_orders
from app.services.rules import RuleResult, can_cancel

mcp = MCPServer(
    name="ShopAssist",
    instructions="Order tools for ShopAssist customer support. "
    "Every tool acts as the signed-in customer; never ask the customer for an account id.",
)

# Tests swap this for their in-memory database session.
session_factory: Callable[[], AbstractContextManager[Session]] = SessionLocal

_READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
_CHANGES_DATA = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)

Reason = Annotated[str | None, Field(max_length=500, description="The customer's reason, in their own words.")]


def _caller(ctx: Context, db: Session) -> Caller:
    """The customer (or guest) behind this request, from the bearer token in the HTTP header."""
    scheme, _, token = ((ctx.headers or {}).get("authorization") or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise ToolError("Not signed in. Ask the customer to log in, or to verify with their order number and email.")
    caller = resolve_caller(db, token.strip())
    if caller is None:
        raise ToolError("The customer's session has expired. Ask them to log in again.")
    return caller


def _customer(ctx: Context, db: Session) -> Caller:
    """Changing an order needs a full password login; a guest token is read-only."""
    caller = _caller(ctx, db)
    if caller.is_guest:
        raise ToolError("Guests can only view their order. Ask the customer to log in with their password to make changes.")
    return caller


def _visible_order(db: Session, caller: Caller, order_number: str) -> Order:
    # Someone else's order and a missing order give the same answer, so order numbers can't be probed.
    order = find_order(db, caller.user.id, order_number) if caller.can_see(order_number) else None
    if order is None:
        raise ToolError(f"No order {order_number.strip().upper()} was found for this customer.")
    return order


@mcp.tool(annotations=_READ_ONLY)
def get_my_orders(ctx: Context) -> list[OrderOut]:
    """List the signed-in customer's orders, newest first, with status, items, total and tracking number."""
    with session_factory() as db:
        caller = _caller(ctx, db)
        if caller.is_guest:
            raise ToolError("A guest can only see the one order they verified. Ask them to log in to see all orders.")
        return [OrderOut.model_validate(o) for o in list_orders(db, caller.user.id)]


@mcp.tool(annotations=_READ_ONLY)
def get_order(order_number: str, ctx: Context) -> OrderOut:
    """Look up one order by its number (e.g. ORD1004): status, items, total, tracking number and dates."""
    with session_factory() as db:
        return OrderOut.model_validate(_visible_order(db, _caller(ctx, db), order_number))


@mcp.tool(annotations=_READ_ONLY)
def check_eligibility(
    order_number: str,
    action: Literal["cancel", "return", "refund"],
    ctx: Context,
    amount: int | None = None,
) -> EligibilityOut:
    """Check whether an order can be cancelled, returned or refunded, before offering it to the customer.

    decision: "approve" = can be done right away, "review" = possible but a team member must approve it,
    "refuse" = not possible (the reason says why and what to do instead).
    For a refund, pass the amount in LKR; leave it out to check a refund of the full remaining amount.
    """
    with session_factory() as db:
        order = _visible_order(db, _caller(ctx, db), order_number)
        result: RuleResult
        if action == "cancel":
            result = can_cancel(order)
        elif action == "return":
            result = support_requests.check_return(db, order)
        else:
            result = support_requests.check_refund(db, order, amount)
        return EligibilityOut(
            order_number=order.order_number, action=RequestType(action), decision=result.decision, reason=result.reason
        )


# --- write tools -------------------------------------------------------------------------
# The agent must get the customer's explicit "yes" before calling these.
# The rules are checked again inside the service, so a skipped or stale check can't do harm.


def _action_out(order: Order, action: RequestType, outcome: support_requests.Outcome) -> ActionOut:
    return ActionOut(order_number=order.order_number, action=action, decision=outcome.decision, message=outcome.message)


@mcp.tool(annotations=_DESTRUCTIVE)
def cancel_order(order_number: str, ctx: Context) -> ActionOut:
    """Cancel an order that hasn't shipped yet. Call only after the customer has confirmed they want it cancelled.

    decision "approve" = cancelled; "refuse" = nothing changed (the message says why).
    """
    with session_factory() as db:
        caller = _customer(ctx, db)
        order = _visible_order(db, caller, order_number)
        return _action_out(order, RequestType.CANCEL, support_requests.cancel_order(db, caller.user, order))


@mcp.tool(annotations=_CHANGES_DATA)
def request_return(order_number: str, ctx: Context, reason: Reason = None) -> ActionOut:
    """Request a return for a delivered order. Call only after the customer has confirmed.

    decision "approve" = return approved now; "review" = sent to a team member, who decides;
    "refuse" = nothing changed (the message says why).
    """
    with session_factory() as db:
        caller = _customer(ctx, db)
        order = _visible_order(db, caller, order_number)
        return _action_out(order, RequestType.RETURN, support_requests.request_return(db, caller.user, order, reason))


@mcp.tool(annotations=_CHANGES_DATA)
def request_refund(order_number: str, amount: int, ctx: Context, reason: Reason = None) -> ActionOut:
    """Request a refund of `amount` LKR on a delivered order. Call only after the customer has confirmed the amount.

    decision "approve" = refund approved now; "review" = sent to a team member, who decides;
    "refuse" = nothing changed (the message says why).
    """
    with session_factory() as db:
        caller = _customer(ctx, db)
        order = _visible_order(db, caller, order_number)
        return _action_out(order, RequestType.REFUND, support_requests.request_refund(db, caller.user, order, amount, reason))


class MCPHttpApp:
    """The ASGI app behind /mcp.

    The SDK's session manager can only be started once, but the FastAPI app starts more than once
    (every test client, every dev-server reload), so each startup builds a fresh one.
    Stateless + JSON responses: every POST is a self-contained request, which is all the agent needs.
    """

    def __init__(self) -> None:
        self._app: ASGIApp | None = None

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        self._app = mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True)
        async with mcp.session_manager.run():
            yield
        self._app = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._app is None:
            raise RuntimeError("The MCP app is not running; start it from the FastAPI lifespan.")
        await self._app(scope, receive, send)


mcp_http_app = MCPHttpApp()
