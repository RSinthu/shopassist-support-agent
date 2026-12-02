"""Order routes. Thin: all ownership checks live in app.services.orders."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.auth.deps import AnyCaller, CurrentUser
from app.db.database import get_db
from app.schemas import OrderOut
from app.services.orders import get_order, list_orders

router = APIRouter(prefix="/orders", tags=["orders"])

_NOT_FOUND = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")


@router.get("", response_model=list[OrderOut])
def my_orders(user: CurrentUser, db: Annotated[Session, Depends(get_db)]) -> list[OrderOut]:
    """All your orders, newest first. Logged-in customers only (guests get 403)."""
    return [OrderOut.model_validate(o) for o in list_orders(db, user.id)]


@router.get("/{order_number}", response_model=OrderOut)
def one_order(order_number: str, caller: AnyCaller, db: Annotated[Session, Depends(get_db)]) -> OrderOut:
    """One order. Customers: any of their own orders. Guests: only the order they verified."""
    if not caller.can_see(order_number):
        raise _NOT_FOUND
    order = get_order(db, caller.user.id, order_number)
    if order is None:
        raise _NOT_FOUND
    return OrderOut.model_validate(order)
