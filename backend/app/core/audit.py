"""The single entry point for writing audit events.

Every mutating action in the application goes through `write_audit_event`. Keeping it to
one function is what makes the audit trail trustworthy — there is exactly one place where
a field could be forgotten, and exactly one place where credentials get scrubbed.
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy.orm import Session

from app.models.audit import AuditAction, AuditEvent, scrub_detail
from app.models.user import User


def client_ip(request: Request | None) -> str:
    """Best-effort client IP, honouring the proxy header Railway sets."""
    if request is None:
        return ""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


def write_audit_event(
    db: Session,
    *,
    action: AuditAction,
    actor: User | None = None,
    actor_email: str = "",
    target_type: str = "",
    target_id: str | int = "",
    summary: str = "",
    detail: dict | None = None,
    request: Request | None = None,
    commit: bool = False,
) -> AuditEvent:
    """Record one auditable action.

    The caller normally leaves ``commit`` False so the event lands in the same transaction
    as the change it describes — either both are persisted or neither is. Pass True only
    for events that must survive independently, such as a failed login.
    """
    event = AuditEvent(
        action=action,
        actor_id=actor.id if actor else None,
        actor_email=(actor.email if actor else actor_email)[:320],
        target_type=str(target_type)[:60],
        target_id=str(target_id)[:120],
        summary=summary[:500],
        detail=scrub_detail(detail),
        ip_address=client_ip(request),
    )
    db.add(event)
    if commit:
        db.commit()
    else:
        db.flush()
    return event
