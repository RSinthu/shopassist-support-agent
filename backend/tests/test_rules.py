"""Business rules. Pure functions, so no database is needed."""

import pytest

from app.db.models import Order, OrderStatus
from app.services.rules import can_cancel


def order_with(status: OrderStatus) -> Order:
    return Order(order_number="ORD9000", status=status, total=999, city="Chennai")


# --- cancel rule ---------------------------------------------------------------


def test_processing_order_can_be_cancelled():
    result = can_cancel(order_with(OrderStatus.PROCESSING))
    assert result.allowed is True


@pytest.mark.parametrize(
    ("status", "hint"),
    [
        (OrderStatus.SHIPPED, "return"),
        (OrderStatus.DELIVERED, "return"),
        (OrderStatus.CANCELLED, "already cancelled"),
    ],
)
def test_other_statuses_cannot_be_cancelled_and_say_why(status, hint):
    result = can_cancel(order_with(status))
    assert result.allowed is False
    assert hint in result.reason


def test_every_status_has_a_cancel_answer():
    # If a new status is ever added, this fails until the rule handles it.
    for status in OrderStatus:
        assert can_cancel(order_with(status)).reason
