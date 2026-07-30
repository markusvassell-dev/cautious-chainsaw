"""Staff-mediated client contact.

The rule under test throughout: this application never sends anything to a client. It
notifies an employee, who contacts the client themselves.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditAction, AuditEvent
from app.models.client_request import ClientRequest, ClientRequestStatus
from app.models.user import User
from app.notifications import notify_staff
from app.notifications.guard import ExternalRecipientBlocked, assert_internal_recipients_only
from app.services.client_requests import (
    compose_client_message,
    compose_staff_email,
    dispatch_due_requests,
    open_or_extend_request,
    resolve_assignee,
)
from tests.conftest import ADMIN_PASSWORD, STAFF_PASSWORD, login

# --- The guard ------------------------------------------------------------


def test_guard_blocks_a_client_address(db: Session, staff_user: User) -> None:
    """The central safety property: a client can never be an outbound recipient."""
    with pytest.raises(ExternalRecipientBlocked):
        assert_internal_recipients_only(db, ["accounts@some-client-company.com"])


def test_guard_blocks_a_mix_of_internal_and_client_addresses(
    db: Session, staff_user: User
) -> None:
    """A client address alongside a valid one must fail the whole send, not be filtered."""
    with pytest.raises(ExternalRecipientBlocked):
        assert_internal_recipients_only(db, [staff_user.email, "cfo@client.example"])


def test_guard_allows_an_active_internal_user(db: Session, staff_user: User) -> None:
    assert assert_internal_recipients_only(db, [staff_user.email]) == [staff_user.email]


def test_guard_blocks_a_deactivated_user(db: Session, staff_user: User) -> None:
    staff_user.is_active = False
    db.commit()
    with pytest.raises(ExternalRecipientBlocked):
        assert_internal_recipients_only(db, [staff_user.email])


def test_guard_rejects_an_empty_recipient_list(db: Session) -> None:
    with pytest.raises(ExternalRecipientBlocked):
        assert_internal_recipients_only(db, [])


def test_notify_staff_propagates_a_blocked_recipient(db: Session, staff_user: User) -> None:
    """A blocked recipient must not be swallowed as a delivery failure."""
    with pytest.raises(ExternalRecipientBlocked):
        notify_staff(db, recipients=["someone@client.example"], subject="x", body="y")


def test_no_channel_configured_returns_empty_rather_than_raising(
    db: Session, staff_user: User
) -> None:
    """With no SMTP and no Karbon, the request still queues in the dashboard."""
    assert notify_staff(db, recipients=[staff_user.email], subject="x", body="y") == []


# --- Recipient resolution -------------------------------------------------


def test_assignee_resolves_to_the_work_item_owner(db: Session, staff_user: User) -> None:
    user, reason = resolve_assignee(db, staff_user.email)
    assert user is not None and user.id == staff_user.id
    assert "assignee" in reason


def test_assignee_falls_back_to_an_admin(db: Session, admin_user: User) -> None:
    user, reason = resolve_assignee(db, "someone-not-here@example.com")
    assert user is not None and user.id == admin_user.id
    assert "administrator" in reason


def test_assignee_resolution_reports_failure_rather_than_guessing(db: Session) -> None:
    user, reason = resolve_assignee(db, "")
    assert user is None
    assert "no active user" in reason


# --- Message composition --------------------------------------------------


def test_client_message_is_plain_and_free_of_internal_detail(
    db: Session, staff_user: User
) -> None:
    request = open_or_extend_request(
        db,
        client_ref="ACME",
        client_name="Acme Holdings",
        work_item_title="2025 corporate bookkeeping",
        missing_items=[
            {"description": "Bank statements", "period": "Jan-Mar 2025"},
            {"description": "Vehicle purchase invoice", "period": ""},
        ],
        assignee_email=staff_user.email,
    )
    subject, body = compose_client_message(request)

    assert "Acme Holdings" in subject
    assert "Bank statements" in body and "Jan-Mar 2025" in body
    assert "Vehicle purchase invoice" in body
    # Nothing internal may leak into what the client reads. Word-boundary matched, so
    # "available" does not count as a hit for "AI".
    for forbidden in ("confidence", "AI", "flag", "flagged", "audit", "journal entry"):
        assert not re.search(rf"\b{re.escape(forbidden)}\b", body, flags=re.IGNORECASE)


def test_staff_email_fences_the_client_message(db: Session, staff_user: User) -> None:
    request = open_or_extend_request(
        db,
        client_ref="ACME",
        client_name="Acme Holdings",
        missing_items=[{"description": "Bank statements"}],
        assignee_email=staff_user.email,
    )
    _, client_body = compose_client_message(request)
    subject, staff_body = compose_staff_email(request, client_body)

    assert "Action needed" in subject
    assert "does not email clients" in staff_body
    assert client_body in staff_body
    assert "--- message to send to the client ---" in staff_body


# --- Quiet-period batching (spec item 8) ----------------------------------


def test_repeat_requests_batch_into_one(db: Session, staff_user: User) -> None:
    first = open_or_extend_request(
        db,
        client_ref="ACME",
        client_name="Acme Holdings",
        work_item_ref="WI-1",
        missing_items=[{"description": "Bank statements"}],
        assignee_email=staff_user.email,
    )
    second = open_or_extend_request(
        db,
        client_ref="ACME",
        client_name="Acme Holdings",
        work_item_ref="WI-1",
        missing_items=[{"description": "Vehicle invoice"}],
        assignee_email=staff_user.email,
    )
    db.commit()

    assert second.id == first.id
    assert len(second.missing_items) == 2
    assert len(db.scalars(select(ClientRequest)).all()) == 1


def test_duplicate_items_are_not_added_twice(db: Session, staff_user: User) -> None:
    open_or_extend_request(
        db,
        client_ref="ACME",
        missing_items=[{"description": "Bank statements"}],
        assignee_email=staff_user.email,
    )
    request = open_or_extend_request(
        db,
        client_ref="ACME",
        missing_items=[{"description": "Bank statements"}],
        assignee_email=staff_user.email,
    )
    db.commit()
    assert len(request.missing_items) == 1


def test_nothing_dispatches_before_the_quiet_period_elapses(
    db: Session, staff_user: User
) -> None:
    open_or_extend_request(
        db,
        client_ref="ACME",
        missing_items=[{"description": "Bank statements"}],
        assignee_email=staff_user.email,
    )
    db.commit()
    assert dispatch_due_requests(db) == 0


def test_request_dispatches_once_the_quiet_period_expires(db: Session, staff_user: User) -> None:
    request = open_or_extend_request(
        db,
        client_ref="ACME",
        client_name="Acme Holdings",
        missing_items=[{"description": "Bank statements"}],
        assignee_email=staff_user.email,
    )
    request.quiet_period_ends_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()

    assert dispatch_due_requests(db) == 1
    db.expire_all()
    assert db.get(ClientRequest, request.id).status is ClientRequestStatus.SENT_TO_STAFF
    assert db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.CLIENT_REQUEST_SENT_TO_STAFF)
    ).all()


# --- API ------------------------------------------------------------------


def test_create_request_through_the_api(staff_client: TestClient, staff_user: User) -> None:
    response = staff_client.post(
        "/api/client-requests",
        json={
            "client_ref": "ACME",
            "client_name": "Acme Holdings",
            "work_item_ref": "WI-1",
            "work_item_title": "2025 corporate bookkeeping",
            "missing_items": [{"description": "Bank statements", "period": "Q1"}],
            "assignee_email": staff_user.email,
        },
    )
    assert response.status_code == 201, response.text

    body = response.json()
    assert body["status"] == "draft"
    assert body["assigned_to_email"] == staff_user.email
    assert "Bank statements" in body["draft_body"]
    assert body["quiet_period_ends_at"] is not None


def test_create_request_requires_at_least_one_item(staff_client: TestClient) -> None:
    response = staff_client.post(
        "/api/client-requests", json={"client_ref": "ACME", "missing_items": []}
    )
    assert response.status_code == 400


def test_marking_sent_requires_it_to_have_been_sent_to_staff(staff_client: TestClient) -> None:
    created = staff_client.post(
        "/api/client-requests",
        json={"client_ref": "ACME", "missing_items": [{"description": "Bank statements"}]},
    ).json()

    response = staff_client.post(f"/api/client-requests/{created['id']}/mark-sent", json={})
    assert response.status_code == 409


def test_full_flow_send_then_mark_sent(
    staff_client: TestClient, db: Session, admin_user: User
) -> None:
    created = staff_client.post(
        "/api/client-requests",
        json={
            "client_ref": "ACME",
            "client_name": "Acme Holdings",
            "missing_items": [{"description": "Bank statements"}],
        },
    ).json()

    # A reviewer (here, an admin) skips the remaining quiet period.
    login(staff_client, admin_user.email, ADMIN_PASSWORD)
    sent = staff_client.post(f"/api/client-requests/{created['id']}/send")
    assert sent.status_code == 200, sent.text
    assert sent.json()["status"] == "sent_to_staff"

    marked = staff_client.post(
        f"/api/client-requests/{created['id']}/mark-sent",
        json={"note": "emailed from Outlook"},
    )
    assert marked.status_code == 200
    assert marked.json()["status"] == "marked_sent_to_client"

    assert db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.CLIENT_REQUEST_MARKED_SENT)
    ).all()


def test_client_request_endpoints_require_a_session(client: TestClient) -> None:
    assert client.get("/api/client-requests").status_code == 401


def test_viewer_cannot_see_the_queue(client: TestClient, viewer_user: User) -> None:
    login(client, viewer_user.email, STAFF_PASSWORD)
    assert client.get("/api/client-requests").status_code == 403
