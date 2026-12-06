"""Customer requests to cancel, return or refund an order.

Every action follows the same steps in one transaction:
1. lock the order row, so two requests for the same order run one after the other;
2. re-check the business rule (never trust an earlier check: the order may have changed);
3. save the change, the support request and the audit entry together in a single commit.

"approve" requests are decided by the system on the spot (decided_by stays empty).
"review" requests are saved as pending for an admin to approve or reject.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.db.models import Order, OrderStatus, RequestStatus, RequestType, SupportRequest, User
from app.services.audit import record
from app.services.rules import Decision, RuleResult, can_cancel, can_refund, can_return

_OPEN = (RequestStatus.PENDING, RequestStatus.APPROVED)  # rejected requests don't count


@dataclass(frozen=True)
class Outcome:
    decision: Decision  # approve = done, review = waiting for an admin, refuse = nothing changed
    message: str  # shown to the customer


# --- checks (also used by the read-only check_eligibility tool) --------------------


def refunded_so_far(db: Session, order_id: int) -> int:
    """LKR already refunded or waiting for approval on this order (rejected requests don't count)."""
    total = db.scalar(
        select(func.coalesce(func.sum(SupportRequest.amount), 0)).where(
            SupportRequest.order_id == order_id,
            SupportRequest.type == RequestType.REFUND,
            SupportRequest.status.in_(_OPEN),
        )
    )
    return int(total)


def _has_open_return(db: Session, order_id: int) -> bool:
    return bool(
        db.scalar(
            select(
                exists().where(
                    SupportRequest.order_id == order_id,
                    SupportRequest.type == RequestType.RETURN,
                    SupportRequest.status.in_(_OPEN),
                )
            )
        )
    )


def check_return(db: Session, order: Order, now: datetime | None = None) -> RuleResult:
    result = can_return(order, now)
    if result.decision != Decision.REFUSE and _has_open_return(db, order.id):
        return RuleResult(Decision.REFUSE, "A return has already been requested for this order.")
    return result


def check_refund(db: Session, order: Order, amount: int | None = None) -> RuleResult:
    """amount=None checks a refund of everything not yet refunded."""
    already = refunded_so_far(db, order.id)
    return can_refund(order, order.total - already if amount is None else amount, already)


# --- actions ---------------------------------------------------------------------------


def _lock(db: Session, order: Order) -> Order:
    # SELECT ... FOR UPDATE on Postgres (SQLite ignores it). populate_existing reloads the
    # order, so the rule sees its latest status rather than what was read before the lock.
    return db.scalars(
        select(Order).where(Order.id == order.id).with_for_update().execution_options(populate_existing=True)
    ).one()


def _save_request(
    db: Session,
    user: User,
    order: Order,
    kind: RequestType,
    decision: Decision,
    *,
    amount: int | None = None,
    reason: str | None = None,
) -> None:
    approved = decision == Decision.APPROVE
    db.add(
        SupportRequest(
            order_id=order.id,
            user_id=user.id,
            type=kind,
            status=RequestStatus.APPROVED if approved else RequestStatus.PENDING,
            amount=amount,
            reason=reason,
            decided_at=datetime.now(UTC) if approved else None,
        )
    )
    action = "order_cancelled" if kind == RequestType.CANCEL else f"{kind.value}_{'approved' if approved else 'requested'}"
    record(db, action, order_id=order.id, actor_id=user.id, details={"amount": amount, "auto_approved": approved})


def cancel_order(db: Session, user: User, order: Order) -> Outcome:
    order = _lock(db, order)
    result = can_cancel(order)
    if result.decision != Decision.APPROVE:
        db.rollback()
        return Outcome(Decision.REFUSE, result.reason)
    order.status = OrderStatus.CANCELLED
    _save_request(db, user, order, RequestType.CANCEL, Decision.APPROVE, amount=order.total)
    db.commit()
    return Outcome(Decision.APPROVE, f"Order {order.order_number} has been cancelled.")


def request_return(db: Session, user: User, order: Order, reason: str | None = None, now: datetime | None = None) -> Outcome:
    order = _lock(db, order)
    result = check_return(db, order, now)
    if result.decision == Decision.REFUSE:
        db.rollback()
        return Outcome(Decision.REFUSE, result.reason)
    _save_request(db, user, order, RequestType.RETURN, result.decision, reason=reason)
    db.commit()
    if result.decision == Decision.APPROVE:
        return Outcome(Decision.APPROVE, f"The return for order {order.order_number} is approved.")
    return Outcome(Decision.REVIEW, f"{result.reason} The request for order {order.order_number} is now with our team.")


def request_refund(db: Session, user: User, order: Order, amount: int, reason: str | None = None) -> Outcome:
    order = _lock(db, order)
    result = check_refund(db, order, amount)
    if result.decision == Decision.REFUSE:
        db.rollback()
        return Outcome(Decision.REFUSE, result.reason)
    _save_request(db, user, order, RequestType.REFUND, result.decision, amount=amount, reason=reason)
    db.commit()
    if result.decision == Decision.APPROVE:
        return Outcome(Decision.APPROVE, f"A refund of LKR {amount} for order {order.order_number} is approved.")
    return Outcome(Decision.REVIEW, f"{result.reason} The request for order {order.order_number} is now with our team.")
