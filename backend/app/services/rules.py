"""Business rules: can_cancel, return window, refund limit.

Plain functions with no database access, so the API, the MCP tools and the agent all
apply exactly the same rules, and the tests need no database.
"""

import enum
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.db.models import Order, OrderStatus

RETURN_WINDOW_DAYS = 7
REFUND_AUTO_LIMIT = 2000  # LKR; refunds above this need an admin


class Decision(enum.StrEnum):
    APPROVE = "approve"  # clear case: the system does it right away
    REVIEW = "review"  # unclear case: goes to the admin queue (human-in-the-loop)
    REFUSE = "refuse"  # not possible at all


@dataclass(frozen=True)
class RuleResult:
    decision: Decision
    reason: str  # shown to the customer, so it says why and what to do instead

    @property
    def allowed(self) -> bool:
        return self.decision == Decision.APPROVE


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)  # SQLite drops timezone info


# --- cancel --------------------------------------------------------------------

_CANCEL_REFUSED = {
    OrderStatus.SHIPPED: "This order has already shipped, so it can't be cancelled. "
    "Once it's delivered you can request a return.",
    OrderStatus.DELIVERED: "This order has already been delivered, so it can't be cancelled. "
    "You can request a return instead.",
    OrderStatus.CANCELLED: "This order is already cancelled.",
}


def can_cancel(order: Order) -> RuleResult:
    """An order can be cancelled only while it is still processing (not yet shipped)."""
    if order.status == OrderStatus.PROCESSING:
        return RuleResult(Decision.APPROVE, "This order hasn't shipped yet, so it can be cancelled.")
    return RuleResult(Decision.REFUSE, _CANCEL_REFUSED[order.status])


# --- return --------------------------------------------------------------------

_RETURN_REFUSED = {
    OrderStatus.PROCESSING: "This order hasn't shipped yet, so there's nothing to return. "
    "You can cancel it instead.",
    OrderStatus.SHIPPED: "This order hasn't been delivered yet. "
    "You can request a return once it arrives.",
    OrderStatus.CANCELLED: "This order was cancelled, so there's nothing to return.",
}


def can_return(order: Order, now: datetime | None = None) -> RuleResult:
    """Delivered within the return window: approved. Delivered earlier: admin review. Otherwise refused."""
    if order.status != OrderStatus.DELIVERED:
        return RuleResult(Decision.REFUSE, _RETURN_REFUSED[order.status])
    if order.delivered_at is None:  # shouldn't happen, but never auto-approve on missing data
        return RuleResult(Decision.REVIEW, "We couldn't confirm the delivery date, so a team member will review this return.")

    now = _as_utc(now) if now else datetime.now(UTC)
    if now - _as_utc(order.delivered_at) <= timedelta(days=RETURN_WINDOW_DAYS):
        return RuleResult(Decision.APPROVE, f"This order was delivered within the last {RETURN_WINDOW_DAYS} days, so it can be returned.")
    return RuleResult(
        Decision.REVIEW,
        f"This order was delivered more than {RETURN_WINDOW_DAYS} days ago, so a team member will review the return.",
    )


# --- refund --------------------------------------------------------------------

_REFUND_REFUSED = {
    OrderStatus.PROCESSING: "This order hasn't shipped yet. Cancel it instead and the full amount is refunded.",
    OrderStatus.SHIPPED: "This order hasn't been delivered yet. You can request a refund once it arrives.",
    OrderStatus.CANCELLED: "This order is cancelled, so its refund is handled with the cancellation.",
}


def can_refund(order: Order, amount: int, already_refunded: int = 0) -> RuleResult:
    """Delivered orders only. Up to REFUND_AUTO_LIMIT in total: approved. Above it: admin review.

    `already_refunded` is what this order has already been refunded or has pending, so the
    limit can't be dodged by asking for several small refunds, and the order can't be refunded
    for more than it cost.
    """
    if order.status != OrderStatus.DELIVERED:
        return RuleResult(Decision.REFUSE, _REFUND_REFUSED[order.status])
    if amount <= 0:
        return RuleResult(Decision.REFUSE, "The refund amount must be more than LKR 0.")

    remaining = order.total - already_refunded
    if remaining <= 0:
        return RuleResult(Decision.REFUSE, "This order has already been fully refunded.")
    if amount > remaining:
        return RuleResult(Decision.REFUSE, f"That's more than the LKR {remaining} still refundable on this order.")

    if already_refunded + amount <= REFUND_AUTO_LIMIT:
        return RuleResult(Decision.APPROVE, f"A refund of LKR {amount} can be issued right away.")
    return RuleResult(
        Decision.REVIEW,
        f"Refunds over LKR {REFUND_AUTO_LIMIT} on an order are checked by a team member, so this one will be reviewed.",
    )
