"""The core security rule: a customer can only ever see their own orders."""

import pytest
from sqlalchemy import select

from app.db.models import User
from app.schemas import OrderOut
from app.services.orders import get_order, list_orders
from scripts.seed import seed


@pytest.fixture
def users(db):
    seed(db)
    return {u.email: u for u in db.scalars(select(User))}


def test_customer_gets_own_order(db, users):
    order = get_order(db, users["sneha@example.com"].id, "ORD1004")
    assert order is not None
    assert order.items[0].product_name == "Smart Watch"


def test_customer_cannot_get_someone_elses_order(db, users):
    # ORD1001 belongs to Arun
    assert get_order(db, users["sneha@example.com"].id, "ORD1001") is None


def test_unknown_order_looks_the_same_as_someone_elses(db, users):
    assert get_order(db, users["sneha@example.com"].id, "ORD9999") is None


def test_list_returns_only_own_orders_newest_first(db, users):
    arun = users["arun@example.com"]
    orders = list_orders(db, arun.id)
    assert {"ORD1001", "ORD1005"} <= {o.order_number for o in orders}
    assert all(o.user_id == arun.id for o in orders)
    assert [o.ordered_at for o in orders] == sorted((o.ordered_at for o in orders), reverse=True)


def test_order_number_input_is_normalised(db, users):
    order = get_order(db, users["sneha@example.com"].id, "  ord1004 ")
    assert order is not None and order.order_number == "ORD1004"


def test_output_schema_exposes_no_private_fields(db, users):
    order = get_order(db, users["sneha@example.com"].id, "ORD1004")
    data = OrderOut.model_validate(order).model_dump()
    assert data["items"][0] == {"sku": "WEA-001", "product_name": "Smart Watch", "quantity": 1, "unit_price": 4999}
    assert not {"user_id", "email", "password_hash", "id"} & data.keys()
