"""Order lookups. Every query is filtered by the owning user_id.

An order that belongs to someone else is treated exactly like one that doesn't exist,
so callers can't learn which order numbers are real.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Order, OrderItem

# Load items and their products in the same round trip instead of one query per order.
_WITH_ITEMS = selectinload(Order.items).selectinload(OrderItem.product)


def list_orders(db: Session, user_id: int) -> list[Order]:
    """All orders of one customer, newest first."""
    query = select(Order).where(Order.user_id == user_id).options(_WITH_ITEMS).order_by(Order.ordered_at.desc())
    return list(db.scalars(query))


def get_order(db: Session, user_id: int, order_number: str) -> Order | None:
    """One order, only if it belongs to this customer. Otherwise None."""
    query = (
        select(Order)
        .where(Order.order_number == order_number.strip().upper(), Order.user_id == user_id)
        .options(_WITH_ITEMS)
    )
    return db.scalars(query).first()
