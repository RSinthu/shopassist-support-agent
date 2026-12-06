"""Cancel / return / refund actions: what they save, and that a refusal saves nothing."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, update

from app.db.models import AuditLog, Order, OrderStatus, RequestStatus, RequestType, SupportRequest, User
from app.services.rules import Decision
from app.services.support_requests import cancel_order, request_refund, request_return
from scripts.seed import seed

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def data(db):
    seed(db, now=NOW)
    return {
        "users": {u.email: u for u in db.scalars(select(User))},
        "orders": {o.order_number: o for o in db.scalars(select(Order))},
    }


def requests_for(db, order: Order) -> list[SupportRequest]:
    return list(db.scalars(select(SupportRequest).where(SupportRequest.order_id == order.id).order_by(SupportRequest.id)))


def audit_actions(db) -> list[tuple[str, int | None]]:
    return [(a.action, a.actor_id) for a in db.scalars(select(AuditLog).order_by(AuditLog.id))]


def nothing_saved(db) -> bool:
    return db.scalar(select(func.count()).select_from(SupportRequest)) == 0 and audit_actions(db) == []


# --- cancel --------------------------------------------------------------------------


def test_cancel_processing_order(db, data):
    rahul, order = data["users"]["rahul@example.com"], data["orders"]["ORD1003"]
    outcome = cancel_order(db, rahul, order)

    assert outcome.decision == Decision.APPROVE
    db.refresh(order)
    assert order.status == OrderStatus.CANCELLED
    [req] = requests_for(db, order)
    assert (req.type, req.status, req.user_id, req.amount) == (RequestType.CANCEL, RequestStatus.APPROVED, rahul.id, order.total)
    assert req.decided_at is not None and req.decided_by is None  # decided by the system
    assert audit_actions(db) == [("order_cancelled", rahul.id)]


def test_refused_cancel_changes_nothing(db, data):
    order = data["orders"]["ORD1002"]  # shipped
    outcome = cancel_order(db, data["users"]["priya@example.com"], order)
    assert outcome.decision == Decision.REFUSE
    db.refresh(order)
    assert order.status == OrderStatus.SHIPPED
    assert nothing_saved(db)


def test_rule_is_rechecked_against_the_latest_order_status(db, data):
    order = data["orders"]["ORD1003"]  # loaded while still processing
    db.execute(update(Order).where(Order.id == order.id).values(status=OrderStatus.SHIPPED))  # ships meanwhile
    db.commit()
    assert cancel_order(db, data["users"]["rahul@example.com"], order).decision == Decision.REFUSE


# --- return --------------------------------------------------------------------------


def test_return_inside_window_is_approved_on_the_spot(db, data):
    sneha, order = data["users"]["sneha@example.com"], data["orders"]["ORD1004"]
    outcome = request_return(db, sneha, order, reason="Strap broke", now=NOW)

    assert outcome.decision == Decision.APPROVE
    [req] = requests_for(db, order)
    assert (req.type, req.status, req.reason) == (RequestType.RETURN, RequestStatus.APPROVED, "Strap broke")
    assert audit_actions(db) == [("return_approved", sneha.id)]


def test_late_return_waits_for_an_admin(db, data):
    arun, order = data["users"]["arun@example.com"], data["orders"]["ORD1001"]  # delivered 12 days ago
    outcome = request_return(db, arun, order, now=NOW)

    assert outcome.decision == Decision.REVIEW
    [req] = requests_for(db, order)
    assert (req.status, req.decided_at) == (RequestStatus.PENDING, None)
    assert audit_actions(db) == [("return_requested", arun.id)]


def test_only_one_open_return_per_order(db, data):
    sneha, order = data["users"]["sneha@example.com"], data["orders"]["ORD1004"]
    request_return(db, sneha, order, now=NOW)
    second = request_return(db, sneha, order, now=NOW)
    assert second.decision == Decision.REFUSE
    assert "already been requested" in second.message
    assert len(requests_for(db, order)) == 1


def test_a_rejected_return_does_not_block_a_new_one(db, data):
    sneha, order = data["users"]["sneha@example.com"], data["orders"]["ORD1004"]
    db.add(SupportRequest(order_id=order.id, user_id=sneha.id, type=RequestType.RETURN, status=RequestStatus.REJECTED))
    db.commit()
    assert request_return(db, sneha, order, now=NOW).decision == Decision.APPROVE


# --- refund --------------------------------------------------------------------------


def test_refunds_add_up_towards_the_limit_and_the_total(db, data):
    sneha, order = data["users"]["sneha@example.com"], data["orders"]["ORD1004"]  # total 4999

    assert request_refund(db, sneha, order, 1500).decision == Decision.APPROVE
    assert request_refund(db, sneha, order, 1000).decision == Decision.REVIEW  # 2500 in total > 2000
    too_much = request_refund(db, sneha, order, 2600)  # only 2499 left
    assert too_much.decision == Decision.REFUSE

    statuses = [(r.amount, r.status) for r in requests_for(db, order)]
    assert statuses == [(1500, RequestStatus.APPROVED), (1000, RequestStatus.PENDING)]
    assert audit_actions(db) == [("refund_approved", sneha.id), ("refund_requested", sneha.id)]


def test_refused_refund_changes_nothing(db, data):
    outcome = request_refund(db, data["users"]["rahul@example.com"], data["orders"]["ORD1003"], 500)  # processing
    assert outcome.decision == Decision.REFUSE
    assert nothing_saved(db)
