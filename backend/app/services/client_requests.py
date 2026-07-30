"""Building and dispatching missing-information requests.

The flow, end to end:

1. Something finds missing items (a person now; the AI engine in Phase 4).
2. `open_or_extend_request` either creates a request or folds the items into the one
   already waiting for this client — spec item 8's quiet period, so a client gets one
   clear message rather than one per upload.
3. Once the quiet period expires, `dispatch_due_requests` composes a client-ready message
   and sends it to the responsible **employee**.
4. The employee emails the client and marks it sent, which is the only way the status
   advances, because the system cannot observe an email it did not send.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.audit import write_audit_event
from app.models.audit import AuditAction
from app.models.client_request import ClientRequest, ClientRequestStatus
from app.models.user import Role, User
from app.notifications import notify_staff
from app.services.settings import get_value as get_setting

logger = logging.getLogger(__name__)


def resolve_assignee(db: Session, assignee_email: str = "") -> tuple[User | None, str]:
    """Decide which member of staff owns this request.

    In order: the Karbon work item's assignee if they are a user here, then the
    configured default, then any active admin. The reason is returned alongside so the
    dashboard can answer "why did this land with me?".
    """
    settings = get_settings()

    if assignee_email:
        user = db.scalar(
            select(User).where(
                User.email == assignee_email.lower().strip(), User.is_active.is_(True)
            )
        )
        if user:
            return user, "Karbon work item assignee"

    if settings.default_staff_email:
        user = db.scalar(
            select(User).where(
                User.email == settings.default_staff_email.lower().strip(),
                User.is_active.is_(True),
            )
        )
        if user:
            return user, "DEFAULT_STAFF_EMAIL fallback"

    admin = db.scalar(
        select(User).where(User.role == Role.ADMIN, User.is_active.is_(True)).order_by(User.id)
    )
    if admin:
        return admin, "fallback to an administrator (no assignee or default configured)"

    return None, "no active user could be resolved"


def compose_client_message(request: ClientRequest) -> tuple[str, str]:
    """Write the message the client will eventually read.

    Spec item 8: use the client's name, reference the organisation, list what is missing
    clearly, avoid internal technical detail, stay professional and concise. Nothing about
    AI, confidence scores, or processing internals belongs here — the employee should be
    able to send this on with little or no editing.
    """
    client_name = request.client_name or "there"
    items = request.missing_items or []

    lines = [f"Hi {client_name},", ""]
    if request.work_item_title:
        lines.append(
            f"We're working through your {request.work_item_title.lower()} and there are a "
            "few items we still need from you before we can finish."
        )
    else:
        lines.append(
            "We're working through your bookkeeping and there are a few items we still "
            "need from you before we can finish."
        )
    lines.append("")

    if items:
        lines.append("Could you please send:")
        lines.append("")
        for item in items:
            description = item.get("description") if isinstance(item, dict) else str(item)
            period = item.get("period", "") if isinstance(item, dict) else ""
            lines.append(f"  - {description}{f' ({period})' if period else ''}")
        lines.append("")

    lines += [
        "If anything on that list isn't available or doesn't apply, just let us know and "
        "we'll work around it.",
        "",
        "Thanks very much,",
    ]

    subject = (
        f"Information needed for {request.client_name}"
        if request.client_name
        else "Information needed to complete your bookkeeping"
    )
    return subject, "\n".join(lines)


def compose_staff_email(request: ClientRequest, client_body: str) -> tuple[str, str]:
    """Wrap the client message in the short internal note the employee reads first.

    The client-ready text is fenced off clearly so it can be copied without picking up
    any of the internal framing around it.
    """
    subject = f"[Action needed] Send client request: {request.client_name or request.client_ref}"
    header = [
        f"Client:     {request.client_name or request.client_ref}",
        f"Work item:  {request.work_item_title or request.work_item_ref or '(not linked)'}",
        f"Items:      {len(request.missing_items or [])} outstanding",
        "",
        "This system does not email clients. Please review the message below, send it to "
        "the client yourself, then mark it sent in the dashboard so the queue stays "
        "accurate.",
        "",
        "--- message to send to the client ---",
        "",
    ]
    footer = ["", "--- end of message ---"]
    return subject, "\n".join(header + [client_body] + footer)


def _refresh_draft(request: ClientRequest) -> None:
    """Keep the client-ready text in step with the item list.

    The draft is a function of the request's contents, so it is rebuilt whenever those
    contents change rather than only at send time. Composing it lazily meant a request
    created by the bookkeeping engine sat in the dashboard with an empty message body
    until the quiet period elapsed — the staff member reviewing the queue saw a request
    with nothing in it, which is exactly when they most need to read what it says.
    """
    request.draft_subject, request.draft_body = compose_client_message(request)


def open_or_extend_request(
    db: Session,
    *,
    client_ref: str,
    client_name: str = "",
    work_item_ref: str = "",
    work_item_title: str = "",
    missing_items: list[dict],
    assignee_email: str = "",
    actor: User | None = None,
) -> ClientRequest:
    """Create a request, or add to the one already waiting for this client.

    Folding into an existing draft is what makes the quiet period work: three uploads in
    ten minutes produce one message, not three.
    """
    now = datetime.now(UTC)

    existing = db.scalar(
        select(ClientRequest)
        .where(
            ClientRequest.client_ref == client_ref,
            ClientRequest.work_item_ref == work_item_ref,
            ClientRequest.status == ClientRequestStatus.DRAFT,
        )
        .order_by(ClientRequest.created_at.desc())
    )

    if existing is not None:
        known = {
            item.get("description") for item in existing.missing_items if isinstance(item, dict)
        }
        added = [item for item in missing_items if item.get("description") not in known]
        if added:
            # Reassign rather than mutate in place: SQLAlchemy does not track in-place
            # changes to a JSON column, and the update would be silently dropped.
            existing.missing_items = [*existing.missing_items, *added]
            # New information restarts the quiet period, so the client gets one message
            # covering everything rather than a follow-up minutes later.
            existing.quiet_period_ends_at = now + timedelta(
                minutes=int(get_setting(db, "missing_info_quiet_period_minutes"))
            )
            _refresh_draft(existing)
        db.flush()
        return existing

    assignee, reason = resolve_assignee(db, assignee_email)
    request = ClientRequest(
        client_ref=client_ref,
        client_name=client_name,
        work_item_ref=work_item_ref,
        work_item_title=work_item_title,
        missing_items=list(missing_items),
        assigned_to_id=assignee.id if assignee else None,
        assignment_reason=reason,
        quiet_period_ends_at=now
        + timedelta(minutes=int(get_setting(db, "missing_info_quiet_period_minutes"))),
    )
    _refresh_draft(request)
    db.add(request)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.CLIENT_REQUEST_DRAFTED,
        actor=actor,
        actor_email="" if actor else "system",
        target_type="client_request",
        target_id=request.id,
        summary=f"Drafted a client request for {client_name or client_ref}",
        detail={
            "item_count": len(missing_items),
            "assigned_to": assignee.email if assignee else None,
            "assignment_reason": reason,
        },
    )
    return request


def dispatch_request(db: Session, request: ClientRequest) -> list[str]:
    """Send one request to its assigned employee. Returns the channels that delivered."""
    if request.assigned_to is None or not request.assigned_to.is_active:
        logger.warning(
            "Client request %s has no active assignee; leaving it in the dashboard queue.",
            request.id,
        )
        return []

    client_subject, client_body = compose_client_message(request)
    request.draft_subject = client_subject
    request.draft_body = client_body

    staff_subject, staff_body = compose_staff_email(request, client_body)
    results = notify_staff(
        db,
        recipients=[request.assigned_to.email],
        subject=staff_subject,
        body=staff_body,
        context={"work_item_ref": request.work_item_ref},
    )

    delivered = [result.channel for result in results if result.delivered]
    request.delivered_via = delivered
    request.status = ClientRequestStatus.SENT_TO_STAFF
    request.sent_to_staff_at = datetime.now(UTC)

    write_audit_event(
        db,
        action=AuditAction.CLIENT_REQUEST_SENT_TO_STAFF,
        actor_email="system",
        target_type="client_request",
        target_id=request.id,
        summary=(
            f"Sent client request for {request.client_name or request.client_ref} "
            f"to {request.assigned_to.email}"
        ),
        detail={"delivered_via": delivered, "item_count": len(request.missing_items or [])},
    )
    db.flush()
    return delivered


def dispatch_due_requests(db: Session) -> int:
    """Send every draft whose quiet period has elapsed. Returns how many went out."""
    now = datetime.now(UTC)
    due = db.scalars(
        select(ClientRequest).where(
            ClientRequest.status == ClientRequestStatus.DRAFT,
            ClientRequest.quiet_period_ends_at.is_not(None),
            ClientRequest.quiet_period_ends_at <= now,
        )
    ).all()

    sent = 0
    for request in due:
        try:
            dispatch_request(db, request)
            sent += 1
        except Exception:  # noqa: BLE001 - one bad request must not stall the queue
            logger.exception("Failed to dispatch client request %s", request.id)
    db.commit()
    return sent
