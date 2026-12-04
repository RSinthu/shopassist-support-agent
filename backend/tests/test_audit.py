"""Audit log: entries are saved in the same transaction as the change they record."""

import pytest
from sqlalchemy import func, select

from app.db.models import AuditLog, Order, OrderStatus, User
from app.services.audit import record
from scripts.seed import seed


@pytest.fixture
def order(db) -> Order:
    seed(db)
    return db.scalars(select(Order).where(Order.order_number == "ORD1003")).one()


def count_entries(db) -> int:
    return db.scalar(select(func.count()).select_from(AuditLog))


def test_entry_is_saved_with_the_change(db, order):
    admin = db.scalars(select(User).where(User.email == "admin@example.com")).one()
    order.status = OrderStatus.CANCELLED
    record(db, "order_cancelled", order_id=order.id, actor_id=admin.id, details={"reason": "customer asked"})
    db.commit()

    entry = db.scalars(select(AuditLog)).one()
    assert (entry.action, entry.order_id, entry.actor_id) == ("order_cancelled", order.id, admin.id)
    assert entry.details == {"reason": "customer asked"}
    assert entry.created_at is not None


def test_system_actions_have_no_actor(db, order):
    record(db, "refund_auto_approved", order_id=order.id, details={"amount": 500})
    db.commit()
    assert db.scalars(select(AuditLog)).one().actor_id is None


def test_rollback_drops_both_the_change_and_its_entry(db, order):
    order.status = OrderStatus.CANCELLED
    record(db, "order_cancelled", order_id=order.id)
    db.rollback()

    assert count_entries(db) == 0
    db.refresh(order)
    assert order.status == OrderStatus.PROCESSING
