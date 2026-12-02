"""Guest access: order number + email unlocks that one order for viewing, nothing else."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.auth.security import create_access_token, decode_access_token
from app.db.models import Order, OrderItem, Product, User
from scripts.seed import seed


@pytest.fixture
def users(db):
    seed(db)
    return {u.email: u for u in db.scalars(select(User))}


def guest_login(client, order_number, email):
    return client.post("/auth/guest", json={"order_number": order_number, "email": email})


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def guest_token(client, order_number="ORD1004", email="sneha@example.com") -> str:
    return guest_login(client, order_number, email).json()["access_token"]


# --- getting a guest token ---------------------------------------------------


def test_matching_order_and_email_gets_short_lived_guest_token(client, users):
    response = guest_login(client, "ORD1004", "sneha@example.com")
    assert response.status_code == 200
    claims = decode_access_token(response.json()["access_token"])
    assert claims["typ"] == "guest"
    assert claims["order"] == "ORD1004"
    assert claims["sub"] == str(users["sneha@example.com"].id)
    assert claims["exp"] - claims["iat"] == 15 * 60


def test_input_is_normalised(client, users):
    assert guest_login(client, " ord1004 ", " Sneha@Example.com ").status_code == 200


def test_wrong_email_and_unknown_order_get_the_same_401(client, users):
    wrong_email = guest_login(client, "ORD1004", "arun@example.com")  # real email, not on this order
    unknown_order = guest_login(client, "ORD9999", "sneha@example.com")
    assert wrong_email.status_code == unknown_order.status_code == 401
    assert wrong_email.json() == unknown_order.json()


# --- what a guest token can and can't do -------------------------------------


def test_guest_can_view_their_order(client, users):
    response = client.get("/orders/ORD1004", headers=bearer(guest_token(client)))
    assert response.status_code == 200
    assert response.json()["items"][0]["product_name"] == "Smart Watch"


def test_guest_cannot_view_other_orders_of_the_same_customer(client, users, db):
    sneha = users["sneha@example.com"]
    watch = db.scalars(select(Product).where(Product.sku == "WEA-001")).one()
    db.add(Order(order_number="ORD5000", user=sneha, total=4999, city="Hyderabad",
                 ordered_at=datetime.now(UTC), items=[OrderItem(product=watch, quantity=1, unit_price=4999)]))
    db.commit()
    token = guest_token(client)
    assert client.get("/orders/ORD5000", headers=bearer(token)).status_code == 404


def test_guest_cannot_view_someone_elses_order(client, users):
    assert client.get("/orders/ORD1001", headers=bearer(guest_token(client))).status_code == 404


def test_guest_is_refused_on_logged_in_only_routes(client, users):
    token = guest_token(client)
    assert client.get("/orders", headers=bearer(token)).status_code == 403
    assert client.get("/auth/me", headers=bearer(token)).status_code == 403


# --- the order routes for logged-in customers --------------------------------


def test_customer_lists_only_own_orders(client, users):
    token = create_access_token(users["arun@example.com"].id, users["arun@example.com"].role)
    numbers = {o["order_number"] for o in client.get("/orders", headers=bearer(token)).json()}
    assert {"ORD1001", "ORD1005"} <= numbers
    assert "ORD1004" not in numbers


def test_customer_gets_404_for_someone_elses_order(client, users):
    token = create_access_token(users["sneha@example.com"].id, users["sneha@example.com"].role)
    assert client.get("/orders/ORD1004", headers=bearer(token)).status_code == 200
    assert client.get("/orders/ORD1001", headers=bearer(token)).status_code == 404
