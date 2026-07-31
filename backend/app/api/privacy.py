"""The deletion and privacy centre (Phase 7).

Spec item 12 requires a deletion control for wrong work and privacy requests, and safeguard
9 adds exporting the audit history. Both are here.

Everything destructive is admin-only and two-step: preview, then execute with a reason and
the counts echoed back. A privacy request is not the moment to discover that "delete this
client" meant more than expected.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.core.deps import require_admin, require_reviewer
from app.db import get_db
from app.models.audit import AuditAction, AuditEvent
from app.models.deletion import DeletionRecord
from app.models.user import User
from app.output.safe_text import spreadsheet_safe
from app.schemas import (
    DeletionExecuteRequest,
    DeletionPlanRequest,
    DeletionRecordRead,
)
from app.services import deletion as deletion_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/privacy", tags=["privacy"])

# The audit export is bounded. An unbounded export of a firm's whole history would be a
# slow query holding a connection open, and nobody reads 400,000 rows in a spreadsheet.
MAX_EXPORT_ROWS = 50_000


@router.post("/deletions/preview")
def preview(
    payload: DeletionPlanRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> dict:
    """Count exactly what a deletion would remove, without removing anything."""
    try:
        return deletion_service.plan(db, payload.scope, payload.target).as_dict()
    except deletion_service.DeletionError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.post(
    "/deletions", response_model=DeletionRecordRead, status_code=status.HTTP_201_CREATED
)
def execute(
    payload: DeletionExecuteRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> DeletionRecordRead:
    """Delete stored work and record that it happened.

    If the caller sent the counts it was shown and they no longer match, the deletion is
    refused. Between previewing and confirming, a sync can bring in new documents — and an
    operator who agreed to remove six things should not silently remove nine.
    """
    try:
        current = deletion_service.plan(db, payload.scope, payload.target)
    except deletion_service.DeletionError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    if (
        payload.confirm_documents is not None
        and payload.confirm_documents != current.documents
    ) or (payload.confirm_runs is not None and payload.confirm_runs != current.runs):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "What is stored has changed since you previewed this — it now covers "
                f"{current.documents} document(s) and {current.runs} run(s). "
                "Preview again and confirm the new figures."
            ),
        )

    try:
        record = deletion_service.execute(
            db,
            payload.scope,
            payload.target,
            reason=payload.reason,
            actor=admin,
            include_firm_wide_rules=payload.include_firm_wide_rules,
        )
    except deletion_service.DeletionError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    db.commit()
    logger.info(
        "Deletion %s: %s %s by %s", record.id, payload.scope.value, payload.target, admin.email
    )
    return DeletionRecordRead.from_model(record)


@router.get("/deletions", response_model=list[DeletionRecordRead])
def list_deletions(
    limit: int = Query(default=100, le=500),
    db: Session = Depends(get_db),
    _: User = Depends(require_reviewer),
) -> list[DeletionRecordRead]:
    """Every deletion this system has carried out.

    Reviewer-readable rather than admin-only: the point of keeping these is that somebody
    can check a privacy request was honoured, and that is not only the admin's job.
    """
    records = db.scalars(
        select(DeletionRecord).order_by(DeletionRecord.requested_at.desc()).limit(limit)
    ).all()
    return [DeletionRecordRead.from_model(record) for record in records]


@router.get("/audit-export")
def export_audit(
    request: Request,
    fmt: str = Query(default="csv", pattern="^(csv|json)$"),
    action: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = Query(default=MAX_EXPORT_ROWS, le=MAX_EXPORT_ROWS),
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> StreamingResponse:
    """Export the audit history (safeguard 9).

    The export itself is audited. An export copies the firm's whole record of who did what
    into a file that leaves the system, and that is exactly the kind of event the trail
    exists to capture.
    """
    query = select(AuditEvent).order_by(AuditEvent.occurred_at.desc())
    if action:
        try:
            query = query.where(AuditEvent.action == AuditAction(action))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown action {action!r}",
            ) from exc
    if since:
        query = query.where(AuditEvent.occurred_at >= since)
    if until:
        query = query.where(AuditEvent.occurred_at <= until)

    events = db.scalars(query.limit(limit)).all()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")

    write_audit_event(
        db,
        action=AuditAction.AUDIT_EXPORTED,
        actor=reviewer,
        target_type="audit",
        target_id="export",
        summary=f"{reviewer.email} exported {len(events)} audit event(s) as {fmt.upper()}",
        detail={
            "format": fmt,
            "rows": len(events),
            "action_filter": action or "",
            "since": since.isoformat() if since else "",
            "until": until.isoformat() if until else "",
        },
        request=request,
    )
    db.commit()

    if fmt == "json":
        body = json.dumps(
            [
                {
                    "id": event.id,
                    "occurred_at": event.occurred_at.isoformat(),
                    "action": event.action.value,
                    "actor_email": event.actor_email,
                    "target_type": event.target_type,
                    "target_id": event.target_id,
                    "summary": event.summary,
                    "detail": event.detail or {},
                    "ip_address": event.ip_address,
                }
                for event in events
            ],
            indent=2,
        )
        return StreamingResponse(
            io.BytesIO(body.encode()),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="audit-{stamp}.json"'
            },
        )

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["id", "occurred_at", "action", "actor_email", "target_type", "target_id",
         "summary", "detail", "ip_address"]
    )
    for event in events:
        # Summaries and targets contain filenames and descriptions that came from outside
        # the firm, and this file is going to be opened in Excel. A field starting with
        # `=` would run as a formula; `spreadsheet_safe` makes it inert text.
        writer.writerow(
            [
                event.id,
                event.occurred_at.isoformat(),
                event.action.value,
                spreadsheet_safe(event.actor_email),
                event.target_type,
                spreadsheet_safe(event.target_id),
                spreadsheet_safe(event.summary),
                spreadsheet_safe(json.dumps(event.detail or {})),
                event.ip_address,
            ]
        )

    return StreamingResponse(
        io.BytesIO(buffer.getvalue().encode()),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="audit-{stamp}.csv"'},
    )
