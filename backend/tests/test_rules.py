"""Business rules. Pure functions, so no database is needed (except the seed check at the end)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db.models import Order, OrderStatus
from app.services.rules import Decision, can_cancel, can_refund, can_return
from scripts.seed import seed

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


def order_with(status: OrderStatus, delivered_at: datetime | None = None, total: int = 999) -> Order:
    return Order(order_number="ORD9000", status=status, total=total, city="Chennai", delivered_at=delivered_at)


def delivered(days_ago: float) -> Order:
    return order_with(OrderStatus.DELIVERED, delivered_at=NOW - timedelta(days=days_ago))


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


# --- return rule ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "hint"),
    [
        (OrderStatus.PROCESSING, "cancel it instead"),
        (OrderStatus.SHIPPED, "once it arrives"),
        (OrderStatus.CANCELLED, "nothing to return"),
    ],
)
def test_undelivered_orders_cannot_be_returned(status, hint):
    result = can_return(order_with(status), now=NOW)
    assert result.decision == Decision.REFUSE
    assert hint in result.reason


@pytest.mark.parametrize("days_ago", [0, 3, 7])
def test_return_inside_window_is_auto_approved(days_ago):
    assert can_return(delivered(days_ago), now=NOW).decision == Decision.APPROVE


@pytest.mark.parametrize("days_ago", [7 + 1 / (24 * 60), 8, 30])  # one minute past day 7 already counts as late
def test_return_after_window_goes_to_admin_review(days_ago):
    assert can_return(delivered(days_ago), now=NOW).decision == Decision.REVIEW


def test_missing_delivery_date_is_never_auto_approved():
    assert can_return(order_with(OrderStatus.DELIVERED), now=NOW).decision == Decision.REVIEW


def test_naive_and_aware_dates_give_the_same_answer():
    # SQLite returns naive datetimes, Postgres returns aware ones.
    naive = order_with(OrderStatus.DELIVERED, delivered_at=(NOW - timedelta(days=3)).replace(tzinfo=None))
    assert can_return(naive, now=NOW).decision == Decision.APPROVE
    assert can_return(naive, now=NOW.replace(tzinfo=None)).decision == Decision.APPROVE


def test_seeded_demo_orders_match_the_return_rule(db):
    seed(db, now=NOW)
    by_number = {o.order_number: o for o in db.scalars(select(Order))}
    assert can_return(by_number["ORD1004"], now=NOW).decision == Decision.APPROVE  # delivered 3 days ago
    assert can_return(by_number["ORD1007"], now=NOW).decision == Decision.APPROVE  # 6 days ago
    assert can_return(by_number["ORD1001"], now=NOW).decision == Decision.REVIEW  # 12 days ago
    assert can_return(by_number["ORD1010"], now=NOW).decision == Decision.REVIEW  # 11 days ago
    assert can_return(by_number["ORD1003"], now=NOW).decision == Decision.REFUSE  # still processing


# --- refund rule ---------------------------------------------------------------


def big_order() -> Order:
    return order_with(OrderStatus.DELIVERED, delivered_at=NOW, total=5000)


@pytest.mark.parametrize(
    ("status", "hint"),
    [
        (OrderStatus.PROCESSING, "Cancel it instead"),
        (OrderStatus.SHIPPED, "once it arrives"),
        (OrderStatus.CANCELLED, "handled with the cancellation"),
    ],
)
def test_undelivered_orders_cannot_be_refunded(status, hint):
    result = can_refund(order_with(status, total=5000), amount=500)
    assert result.decision == Decision.REFUSE
    assert hint in result.reason


@pytest.mark.parametrize("amount", [0, -100])
def test_refund_amount_must_be_positive(amount):
    assert can_refund(big_order(), amount=amount).decision == Decision.REFUSE


@pytest.mark.parametrize("amount", [1, 1500, 2000])
def test_refund_up_to_limit_is_auto_approved(amount):
    assert can_refund(big_order(), amount=amount).decision == Decision.APPROVE


@pytest.mark.parametrize("amount", [2001, 5000])
def test_refund_over_limit_goes_to_admin_review(amount):
    assert can_refund(big_order(), amount=amount).decision == Decision.REVIEW


def test_refund_cannot_exceed_order_total():
    result = can_refund(big_order(), amount=5001)
    assert result.decision == Decision.REFUSE
    assert "LKR 5000" in result.reason


def test_small_refunds_cannot_be_split_to_dodge_the_limit():
    # 1500 already refunded + 1000 now = 2500 in total, which is over the limit.
    assert can_refund(big_order(), amount=1000, already_refunded=1500).decision == Decision.REVIEW


def test_refunds_count_towards_the_order_total():
    result = can_refund(big_order(), amount=1500, already_refunded=4000)
    assert result.decision == Decision.REFUSE
    assert "LKR 1000" in result.reason
    assert "fully refunded" in can_refund(big_order(), amount=1, already_refunded=5000).reason
