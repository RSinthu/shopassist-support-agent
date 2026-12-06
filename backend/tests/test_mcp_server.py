"""MCP server over HTTP: JSON-RPC calls to /mcp, the same way the agent will call it."""

from contextlib import nullcontext
from itertools import count

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth.security import create_access_token, create_guest_token
from app.db.models import Order, RequestStatus, RequestType, SupportRequest, User
from app.main import app
from app.mcp_server import server
from scripts.seed import seed

# The MCP SDK only accepts localhost Host headers (DNS-rebinding protection), so no "testserver".
BASE_URL = "http://localhost:8000"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
_ids = count(1)


@pytest.fixture
def mcp_client(db, monkeypatch):
    seed(db)
    monkeypatch.setattr(server, "session_factory", lambda: nullcontext(db))
    with TestClient(app, base_url=BASE_URL) as client:
        yield client


@pytest.fixture
def users(db, mcp_client):
    return {u.email: u for u in db.scalars(select(User))}


def rpc(client, method: str, params: dict | None = None, token: str | None = None) -> dict:
    headers = HEADERS | ({"Authorization": f"Bearer {token}"} if token else {})
    response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": next(_ids), "method": method, "params": params or {}})
    assert response.status_code == 200
    return response.json()["result"]


def call(client, tool: str, token: str | None = None, **arguments) -> dict:
    return rpc(client, "tools/call", {"name": tool, "arguments": arguments}, token)


def error_text(result: dict) -> str:
    assert result["isError"] is True
    return result["content"][0]["text"]


def customer_token(users, email: str) -> str:
    return create_access_token(users[email].id, users[email].role)


# --- the tool list -----------------------------------------------------------------


def test_lists_tools_without_any_customer_id_argument(mcp_client):
    tools = {t["name"]: t for t in rpc(mcp_client, "tools/list")["tools"]}
    read_only = {"get_my_orders", "get_order", "check_eligibility"}
    assert set(tools) == read_only | {"cancel_order", "request_return", "request_refund"}
    assert all(tools[name]["annotations"]["readOnlyHint"] is (name in read_only) for name in tools)
    assert tools["cancel_order"]["annotations"]["destructiveHint"] is True
    # Who the customer is comes from the token only; the model has no way to pass it.
    properties = {name: set(t["inputSchema"].get("properties", {})) for name, t in tools.items()}
    assert properties == {
        "get_my_orders": set(),
        "get_order": {"order_number"},
        "check_eligibility": {"order_number", "action", "amount"},
        "cancel_order": {"order_number"},
        "request_return": {"order_number", "reason"},
        "request_refund": {"order_number", "amount", "reason"},
    }


# --- who is calling -------------------------------------------------------------------


def test_no_token_is_refused(mcp_client):
    assert "Not signed in" in error_text(call(mcp_client, "get_order", order_number="ORD1004"))


def test_invalid_token_is_refused(mcp_client):
    assert "expired" in error_text(call(mcp_client, "get_order", token="not-a-jwt", order_number="ORD1004"))


# --- reading orders -------------------------------------------------------------------


def test_customer_lists_only_own_orders(mcp_client, users):
    result = call(mcp_client, "get_my_orders", customer_token(users, "arun@example.com"))
    numbers = {o["order_number"] for o in result["structuredContent"]["result"]}
    assert {"ORD1001", "ORD1005"} <= numbers
    assert "ORD1004" not in numbers


def test_customer_gets_own_order(mcp_client, users):
    result = call(mcp_client, "get_order", customer_token(users, "sneha@example.com"), order_number="ord1004")
    order = result["structuredContent"]
    assert (order["order_number"], order["status"]) == ("ORD1004", "delivered")
    assert order["items"][0]["product_name"] == "Smart Watch"


def test_someone_elses_order_looks_the_same_as_a_missing_one(mcp_client, users):
    token = customer_token(users, "sneha@example.com")
    other = error_text(call(mcp_client, "get_order", token, order_number="ORD1001"))  # Arun's
    missing = error_text(call(mcp_client, "get_order", token, order_number="ORD9999"))
    assert other.replace("ORD1001", "X") == missing.replace("ORD9999", "X")


def test_guest_sees_only_their_one_order(mcp_client, users):
    token = create_guest_token(users["sneha@example.com"].id, "ORD1004")
    assert call(mcp_client, "get_order", token, order_number="ORD1004")["structuredContent"]["order_number"] == "ORD1004"
    assert "No order" in error_text(call(mcp_client, "get_order", token, order_number="ORD1001"))
    assert "guest" in error_text(call(mcp_client, "get_my_orders", token))


# --- eligibility checks -----------------------------------------------------------------


def check(client, token, order_number, action, **extra) -> dict:
    return call(client, "check_eligibility", token, order_number=order_number, action=action, **extra)["structuredContent"]


def test_eligibility_uses_the_business_rules(mcp_client, users):
    rahul, sneha, arun = (customer_token(users, f"{n}@example.com") for n in ("rahul", "sneha", "arun"))
    assert check(mcp_client, rahul, "ORD1003", "cancel")["decision"] == "approve"  # processing
    assert check(mcp_client, sneha, "ORD1004", "cancel")["decision"] == "refuse"  # delivered
    assert check(mcp_client, sneha, "ORD1004", "return")["decision"] == "approve"  # delivered 3 days ago
    assert check(mcp_client, arun, "ORD1001", "return")["decision"] == "review"  # delivered 12 days ago
    assert check(mcp_client, sneha, "ORD1004", "refund", amount=500)["decision"] == "approve"
    assert check(mcp_client, sneha, "ORD1004", "refund")["decision"] == "review"  # full LKR 4999 is over the limit


def test_unknown_action_is_rejected_by_the_schema(mcp_client, users):
    result = call(mcp_client, "check_eligibility", customer_token(users, "sneha@example.com"), order_number="ORD1004", action="delete")
    assert result["isError"] is True


def test_refund_check_counts_earlier_refunds(mcp_client, users, db):
    sneha = users["sneha@example.com"]
    order = db.scalars(select(Order).where(Order.order_number == "ORD1004")).one()  # total LKR 4999
    db.add_all([
        SupportRequest(order_id=order.id, user_id=sneha.id, type=RequestType.REFUND, amount=4000, status=RequestStatus.PENDING),
        SupportRequest(order_id=order.id, user_id=sneha.id, type=RequestType.REFUND, amount=900, status=RequestStatus.REJECTED),
    ])
    db.commit()
    result = check(mcp_client, customer_token(users, "sneha@example.com"), "ORD1004", "refund", amount=1000)
    assert result["decision"] == "refuse"
    assert "LKR 999" in result["reason"]  # 4999 - 4000 pending; the rejected 900 doesn't count


# --- write tools ---------------------------------------------------------------------------


def test_customer_cancels_own_processing_order(mcp_client, users):
    token = customer_token(users, "rahul@example.com")
    result = call(mcp_client, "cancel_order", token, order_number="ORD1003")["structuredContent"]
    assert (result["decision"], result["message"]) == ("approve", "Order ORD1003 has been cancelled.")
    assert call(mcp_client, "get_order", token, order_number="ORD1003")["structuredContent"]["status"] == "cancelled"
    assert call(mcp_client, "cancel_order", token, order_number="ORD1003")["structuredContent"]["decision"] == "refuse"


def test_cannot_cancel_someone_elses_order(mcp_client, users, db):
    result = call(mcp_client, "cancel_order", customer_token(users, "sneha@example.com"), order_number="ORD1003")  # Rahul's
    assert "No order" in error_text(result)
    order = db.scalars(select(Order).where(Order.order_number == "ORD1003")).one()
    db.refresh(order)
    assert order.status.value == "processing"


def test_guest_cannot_change_anything(mcp_client, users):
    token = create_guest_token(users["sneha@example.com"].id, "ORD1004")
    for tool, args in [("cancel_order", {}), ("request_return", {}), ("request_refund", {"amount": 100})]:
        assert "log in with their password" in error_text(call(mcp_client, tool, token, order_number="ORD1004", **args))


def test_return_and_refund_requests(mcp_client, users):
    sneha, arun = customer_token(users, "sneha@example.com"), customer_token(users, "arun@example.com")
    ret = call(mcp_client, "request_return", sneha, order_number="ORD1004", reason="Too small")["structuredContent"]
    assert ret["decision"] == "approve"  # delivered 3 days ago
    assert check(mcp_client, sneha, "ORD1004", "return")["decision"] == "refuse"  # already requested

    late = call(mcp_client, "request_return", arun, order_number="ORD1001")["structuredContent"]
    assert late["decision"] == "review"  # delivered 12 days ago
    assert "now with our team" in late["message"]

    refund = call(mcp_client, "request_refund", sneha, order_number="ORD1004", amount=500)["structuredContent"]
    assert (refund["decision"], refund["action"]) == ("approve", "refund")


def test_overlong_reason_is_rejected_by_the_schema(mcp_client, users):
    result = call(mcp_client, "request_return", customer_token(users, "sneha@example.com"), order_number="ORD1004", reason="x" * 501)
    assert result["isError"] is True
