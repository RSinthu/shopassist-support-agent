"""Login route. Uses the standard OAuth2 password form, so the Authorize button in /docs works.

The form field is called "username" by the OAuth2 standard; we use it for the email.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser
from app.auth.security import create_access_token
from app.db.database import get_db
from app.schemas import TokenResponse, UserOut
from app.services.users import authenticate_user

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
def login(
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    user = authenticate_user(db, form.username, form.password)
    if user is None:
        # Same message for unknown email and wrong password, so emails can't be probed.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return TokenResponse(access_token=create_access_token(user.id, user.role))


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> UserOut:
    """The logged-in user's own profile."""
    return UserOut.model_validate(user)
