"""Create pending requests, approve/reject them, write the audit log."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import RequestStatus, RequestType, SupportRequest


def refunded_so_far(db: Session, order_id: int) -> int:
    """Rupees already refunded or waiting for approval on this order (rejected requests don't count)."""
    total = db.scalar(
        select(func.coalesce(func.sum(SupportRequest.amount), 0)).where(
            SupportRequest.order_id == order_id,
            SupportRequest.type == RequestType.REFUND,
            SupportRequest.status.in_([RequestStatus.PENDING, RequestStatus.APPROVED]),
        )
    )
    return int(total)
