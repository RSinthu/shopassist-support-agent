"""Business rules: can_cancel, return window, refund limit.

Plain functions with no database access, so the API, the MCP tools and the agent all
apply exactly the same rules, and the tests need no database.
"""

from dataclasses import dataclass

from app.db.models import Order, OrderStatus


@dataclass(frozen=True)
class RuleResult:
    allowed: bool
    reason: str  # shown to the customer, so it says why and what to do instead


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
        return RuleResult(True, "This order hasn't shipped yet, so it can be cancelled.")
    return RuleResult(False, _CANCEL_REFUSED[order.status])
