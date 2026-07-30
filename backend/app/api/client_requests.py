"""The missing-information queue.

Everything here concerns requests addressed to a member of staff. There is deliberately
no endpoint that emails a client — that is the employee's job, and this system's job is
to prepare the message and record what happened.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.core.deps import require_reviewer, require_staff
from app.db import get_db
from app.models.audit import AuditAction
from app.models.client_request import ClientRequest, ClientRequestStatus
from app.models.user import User
from app.schemas import ClientRequestCreate, ClientRequestRead, MarkSentRequest
from app.services.client_requests import (
    compose_client_message,
    dispatch_request,
    open_or_extend_request,
)

router = APIRouter(prefix="/api/client-requests", tags=["client requests"])


def _get_request_or_404(db: Session, request_id: int) -> ClientRequest:
    found = db.get(ClientRequest, request_id)
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
    return found


@router.get("", response_model=list[ClientRequestRead])
def list_requests(
    open_only: bool = True,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[ClientRequestRead]:
    query = select(ClientRequest).order_by(ClientRequest.created_at.desc())
    if open_only:
        query = query.where(
            ClientRequest.status.notin_(
                [ClientRequestStatus.RESOLVED, ClientRequestStatus.CANCELLED]
            )
        )
    return [ClientRequestRead.from_model(item) for item in db.scalars(query.limit(200))]


@router.post("", response_model=ClientRequestRead, status_code=status.HTTP_201_CREATED)
def create_request(
    payload: ClientRequestCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
) -> ClientRequestRead:
    """Raise a missing-information request.

    Created by a person today. From Phase 4 the AI engine calls the same service function
    when it finds something missing, which is why the batching logic lives in the service
    rather than here.
    """
    if not payload.missing_items:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="List at least one missing item.",
        )

    client_request = open_or_extend_request(
        db,
        client_ref=payload.client_ref,
        client_name=payload.client_name,
        work_item_ref=payload.work_item_ref,
        work_item_title=payload.work_item_title,
        missing_items=[item.model_dump() for item in payload.missing_items],
        assignee_email=payload.assignee_email,
        actor=user,
    )
    # Show the employee what the client will receive, before anything is sent.
    subject, body = compose_client_message(client_request)
    client_request.draft_subject = subject
    client_request.draft_body = body
    db.commit()
    return ClientRequestRead.from_model(client_request)


@router.post("/{request_id}/send", response_model=ClientRequestRead)
def send_now(
    request_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_reviewer),
) -> ClientRequestRead:
    """Skip the remaining quiet period and notify the assigned employee now."""
    client_request = _get_request_or_404(db, request_id)
    if client_request.status != ClientRequestStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This request is already {client_request.status.value}.",
        )

    dispatch_request(db, client_request)
    db.commit()
    return ClientRequestRead.from_model(client_request)


@router.post("/{request_id}/mark-sent", response_model=ClientRequestRead)
def mark_sent_to_client(
    request_id: int,
    request: Request,
    # Every field on MarkSentRequest is optional, so a caller with nothing to add should
    # not have to post an empty object just to satisfy the parser.
    payload: MarkSentRequest = Body(default_factory=MarkSentRequest),
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
) -> ClientRequestRead:
    """Record that the employee has emailed the client.

    Only a person can set this. The system did not send the email, so it cannot know it
    went out — and a queue that guesses is a queue that misleads.
    """
    client_request = _get_request_or_404(db, request_id)
    if client_request.status == ClientRequestStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This request has not been sent to a staff member yet.",
        )

    client_request.status = ClientRequestStatus.MARKED_SENT_TO_CLIENT
    client_request.marked_sent_at = datetime.now(UTC)
    client_request.marked_sent_by_id = user.id

    write_audit_event(
        db,
        action=AuditAction.CLIENT_REQUEST_MARKED_SENT,
        actor=user,
        target_type="client_request",
        target_id=client_request.id,
        summary=(
            f"{user.email} confirmed sending the request to "
            f"{client_request.client_name or client_request.client_ref}"
        ),
        detail={"note": payload.note} if payload.note else {},
        request=request,
    )
    db.commit()
    return ClientRequestRead.from_model(client_request)


@router.post("/{request_id}/resolve", response_model=ClientRequestRead)
def resolve_request(
    request_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
) -> ClientRequestRead:
    """Close the request — the client has provided what was missing."""
    client_request = _get_request_or_404(db, request_id)
    client_request.status = ClientRequestStatus.RESOLVED
    client_request.resolved_at = datetime.now(UTC)

    write_audit_event(
        db,
        action=AuditAction.CLIENT_REQUEST_RESOLVED,
        actor=user,
        target_type="client_request",
        target_id=client_request.id,
        summary=(
            f"Resolved the request for "
            f"{client_request.client_name or client_request.client_ref}"
        ),
        request=request,
    )
    db.commit()
    return ClientRequestRead.from_model(client_request)
