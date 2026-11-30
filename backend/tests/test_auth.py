"""Login: right credentials get a token that identifies the user; anything else gets 401."""

import jwt
import pytest
from sqlalchemy import select

from app.auth.security import create_access_token, decode_access_token
from app.db.models import Role, User
from scripts.seed import ADMIN_EMAIL, DEMO_PASSWORD, seed


@pytest.fixture
def users(db):
    seed(db)
    return {u.email: u for u in db.scalars(select(User))}


def login(client, email, password):
    return client.post("/auth/login", data={"username": email, "password": password})


def test_correct_login_returns_token_for_that_user(client, users):
    response = login(client, "sneha@example.com", DEMO_PASSWORD)
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    claims = decode_access_token(body["access_token"])
    assert claims["sub"] == str(users["sneha@example.com"].id)
    assert claims["role"] == "customer"


def test_admin_token_carries_admin_role(client, users):
    token = login(client, ADMIN_EMAIL, DEMO_PASSWORD).json()["access_token"]
    assert decode_access_token(token)["role"] == "admin"


def test_email_is_case_insensitive(client, users):
    assert login(client, "  Sneha@Example.com ", DEMO_PASSWORD).status_code == 200


def test_wrong_password_and_unknown_email_get_the_same_401(client, users):
    wrong_password = login(client, "sneha@example.com", "wrong")
    unknown_email = login(client, "nobody@example.com", DEMO_PASSWORD)
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()


def test_tampered_token_is_rejected():
    token = create_access_token(1, Role.CUSTOMER)
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(token[:-2] + ("AA" if not token.endswith("AA") else "BB"))
