"""Token checks on protected routes: no/bad token -> 401, customer on admin route -> 403."""

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import APIRouter
from sqlalchemy import select

from app.auth.deps import AdminUser
from app.auth.security import create_access_token
from app.config import get_settings
from app.db.models import Role, User
from app.main import app
from scripts.seed import ADMIN_EMAIL, seed

#Test-only route exercises require_admin now.
_test_router = APIRouter()


@_test_router.get("/test/admin-only")
def admin_only(admin: AdminUser) -> dict:
    return {"ok": True}


app.include_router(_test_router)


@pytest.fixture
def users(db):
    seed(db)
    return {u.email: u for u in db.scalars(select(User))}


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def token_for(user: User) -> str:
    return create_access_token(user.id, user.role)


def test_me_returns_own_profile(client, users):
    sneha = users["sneha@example.com"]
    response = client.get("/auth/me", headers=bearer(token_for(sneha)))
    assert response.status_code == 200
    assert response.json() == {"name": "Sneha Reddy", "email": "sneha@example.com", "role": "customer"}


def test_no_token_is_401(client, users):
    assert client.get("/auth/me").status_code == 401


def test_garbage_token_is_401(client, users):
    assert client.get("/auth/me", headers=bearer("not-a-jwt")).status_code == 401


def test_expired_token_is_401(client, users):
    settings = get_settings()
    past = datetime.now(UTC) - timedelta(hours=2)
    expired = jwt.encode(
        {"sub": str(users["sneha@example.com"].id), "role": "customer", "iat": past, "exp": past + timedelta(minutes=1)},
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    assert client.get("/auth/me", headers=bearer(expired)).status_code == 401


def test_token_for_missing_user_is_401(client, users):
    assert client.get("/auth/me", headers=bearer(create_access_token(99999, Role.CUSTOMER))).status_code == 401


def test_customer_on_admin_route_is_403(client, users):
    response = client.get("/test/admin-only", headers=bearer(token_for(users["sneha@example.com"])))
    assert response.status_code == 403


def test_admin_on_admin_route_is_200(client, users):
    response = client.get("/test/admin-only", headers=bearer(token_for(users[ADMIN_EMAIL])))
    assert response.status_code == 200


def test_role_comes_from_database_not_token(client, users):
    # A customer's id inside a token that claims "admin" must still be refused.
    forged_role = create_access_token(users["sneha@example.com"].id, Role.ADMIN)
    assert client.get("/test/admin-only", headers=bearer(forged_role)).status_code == 403
