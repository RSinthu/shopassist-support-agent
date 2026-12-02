"""Password hashing (Argon2) and JWT access tokens.

Only password hashes are stored, never passwords. Tokens carry the user id and role,
so every request can be tied to one user without trusting anything the client or AI says.
"""

from datetime import UTC, datetime, timedelta

import jwt
from pwdlib import PasswordHash

from app.config import get_settings
from app.db.models import Role

_password_hash = PasswordHash.recommended()  # Argon2


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    return _password_hash.verify(password, hashed)


USER_TOKEN = "user"  # full login with a password
GUEST_TOKEN = "guest"  # order number + email; unlocks one order only


def _encode(claims: dict, minutes: int) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    claims = {**claims, "iat": now, "exp": now + timedelta(minutes=minutes)}
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=settings.jwt_algorithm)


def create_access_token(user_id: int, role: Role) -> str:
    claims = {"sub": str(user_id), "typ": USER_TOKEN, "role": role.value}
    return _encode(claims, get_settings().access_token_minutes)


def create_guest_token(user_id: int, order_number: str) -> str:
    """Token for the owner of one order, limited to that order and a short lifetime."""
    claims = {"sub": str(user_id), "typ": GUEST_TOKEN, "order": order_number}
    return _encode(claims, get_settings().guest_token_minutes)


def decode_access_token(token: str) -> dict:
    """Return the token's claims. Raises jwt.InvalidTokenError if it is invalid or expired."""
    settings = get_settings()
    return jwt.decode(
        token,
        settings.jwt_secret.get_secret_value(),
        algorithms=[settings.jwt_algorithm],
        options={"require": ["sub", "exp", "typ"]},
    )
