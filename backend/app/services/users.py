"""User lookups and login checks."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.security import hash_password, verify_password
from app.db.models import User

# Used when the email doesn't exist, so a wrong email takes as long as a wrong password
# and attackers can't discover which emails are registered by timing the response.
_DUMMY_HASH = hash_password("not-a-real-password")


def authenticate_user(db: Session, email: str, password: str) -> User | None:
    """Return the user if the email and password match, otherwise None."""
    user = db.scalars(select(User).where(User.email == email.strip().lower())).first()
    if user is None:
        verify_password(password, _DUMMY_HASH)
        return None
    return user if verify_password(password, user.password_hash) else None
