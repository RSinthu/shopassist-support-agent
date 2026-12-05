"""FastAPI dependencies that turn the request's token into who is calling.

Use them in routes as:
    def route(caller: AnyCaller): ...    -> logged-in user OR guest (check caller.can_see(order))
    def route(user: CurrentUser): ...    -> logged-in users only; no token 401, guest 403
    def route(admin: AdminUser): ...     -> admins only, else 403
"""

from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.auth.security import GUEST_TOKEN, USER_TOKEN, decode_access_token
from app.db.database import get_db
from app.db.models import Role, User

# Reads "Authorization: Bearer <token>" and powers the Authorize button in /docs.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Could not validate credentials",
    headers={"WWW-Authenticate": "Bearer"},
)


@dataclass(frozen=True)
class Caller:
    user: User  # for a guest: the owner of the order they verified
    guest_order: str | None = None  # set only for guests: the one order they may see

    @property
    def is_guest(self) -> bool:
        return self.guest_order is not None

    def can_see(self, order_number: str) -> bool:
        """Guests are limited to their one order; ownership is still checked by the order service."""
        return not self.is_guest or order_number.strip().upper() == self.guest_order


def resolve_caller(db: Session, token: str) -> Caller | None:
    """Token -> Caller, or None if the token is invalid, expired or its user is gone.

    Shared by the REST API (get_caller below) and the MCP server, so both check tokens the same way.
    """
    try:
        claims = decode_access_token(token)
        user_id = int(claims["sub"])
    except (jwt.InvalidTokenError, ValueError):
        return None
    # Load from the database rather than trusting the token alone:
    # a deleted user loses access, and the role always comes from the database.
    user = db.get(User, user_id)
    if user is None:
        return None
    if claims["typ"] == USER_TOKEN:
        return Caller(user=user)
    if claims["typ"] == GUEST_TOKEN and isinstance(claims.get("order"), str):
        return Caller(user=user, guest_order=claims["order"])
    return None


def get_caller(
    token: Annotated[str, Depends(oauth2_scheme)],
    db: Annotated[Session, Depends(get_db)],
) -> Caller:
    caller = resolve_caller(db, token)
    if caller is None:
        raise _UNAUTHORIZED
    return caller


AnyCaller = Annotated[Caller, Depends(get_caller)]


def get_current_user(caller: AnyCaller) -> User:
    if caller.is_guest:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Please log in with your password to do this")
    return caller.user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_admin(user: CurrentUser) -> User:
    if user.role is not Role.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


AdminUser = Annotated[User, Depends(require_admin)]
