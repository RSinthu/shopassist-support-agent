"""Audit log: a permanent record of every change the system or an admin makes.

`record()` only adds the entry to the caller's session. The caller commits once, so the
action and its log entry are saved together or not at all: no change without a record,
and no record of a change that failed.
"""

from typing import Any

from sqlalchemy.orm import Session

from app.db.models import AuditLog


def record(
    db: Session,
    action: str,
    *,
    order_id: int | None = None,
    actor_id: int | None = None,  # None = done automatically by the system
    details: dict[str, Any] | None = None,
) -> AuditLog:
    entry = AuditLog(action=action, order_id=order_id, actor_id=actor_id, details=details)
    db.add(entry)
    return entry
