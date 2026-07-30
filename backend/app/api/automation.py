"""Operator settings and the automation controls (Phase 6).

Spec item 10 wants the important settings editable from the dashboard rather than
hard-coded, and safeguard 4 lists the controls a team needs over a running automation:
pause, resume, rerun, force human review, approve, reject, reprocess.

Approve and reject live with the things being approved — runs in `runs.py`, packages in
`outputs.py`. What is here is everything else.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.ai import RunBlocked, start_run
from app.ai.provider import AIError
from app.core.audit import write_audit_event
from app.core.deps import require_admin, require_reviewer, require_staff
from app.db import get_db
from app.models.audit import AuditAction
from app.models.run import BookkeepingRun, RunStatus
from app.models.user import User
from app.models.work_item import WorkItem
from app.schemas import PauseRequest, RunRead, SettingRead, SettingWriteRequest
from app.services import settings as settings_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/automation", tags=["automation"])


@router.get("/settings", response_model=list[SettingRead])
def list_settings(
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[SettingRead]:
    """Every editable setting, its value, and whether that came from here or the deploy."""
    return [SettingRead(**item) for item in settings_service.runtime(db)]


@router.put("/settings/{key}", response_model=list[SettingRead])
def write_setting(
    key: str,
    payload: SettingWriteRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> list[SettingRead]:
    """Change a firm-wide setting.

    Admin only. These apply to every client at once — the review mode here decides what
    happens to work for clients nobody has configured individually, which is most of them.
    """
    try:
        settings_service.set_value(db, key, payload.value, actor=admin, note=payload.note)
    except settings_service.SettingError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    db.commit()
    return [SettingRead(**item) for item in settings_service.runtime(db)]


@router.delete("/settings/{key}", response_model=list[SettingRead])
def reset_setting(
    key: str,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> list[SettingRead]:
    """Drop the override so the deployed value applies again."""
    try:
        settings_service.clear_value(db, key, actor=admin)
    except settings_service.SettingError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    db.commit()
    return [SettingRead(**item) for item in settings_service.runtime(db)]


@router.post("/pause", response_model=list[SettingRead])
def pause(
    payload: PauseRequest,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> list[SettingRead]:
    """Stop or restart every run and upload, firm-wide (safeguard 4).

    Reviewer rather than admin, deliberately: stopping the automation is the safe
    direction, and someone who has noticed something wrong should not have to find an
    admin first. Resuming is the same call, which keeps the pair symmetrical in the trail.
    """
    settings_service.set_value(
        db, "automation_paused", payload.paused, actor=reviewer, note=payload.reason
    )
    write_audit_event(
        db,
        action=AuditAction.AUTOMATION_PAUSED if payload.paused
        else AuditAction.AUTOMATION_RESUMED,
        actor=reviewer,
        target_type="automation",
        target_id="firm",
        summary=(
            f"{reviewer.email} {'paused' if payload.paused else 'resumed'} all automation"
        ),
        detail={"reason": payload.reason[:500]},
        request=request,
    )
    db.commit()
    return [SettingRead(**item) for item in settings_service.runtime(db)]


@router.post("/runs/{run_id}/force-review", response_model=RunRead)
def force_review(
    run_id: int,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
    payload: PauseRequest | None = Body(default=None),
) -> RunRead:
    """Send a finished run back for human review (safeguard 4).

    Clearing the approval is the point: a run somebody has doubts about must not stay
    approved while those doubts are unresolved, and a package generated from it afterwards
    re-runs the gate and finds it unapproved.
    """
    run = db.get(BookkeepingRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    if run.status in {RunStatus.QUEUED, RunStatus.RUNNING}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This run has not finished yet."
        )

    run.status = RunStatus.NEEDS_REVIEW
    run.approved_at = None
    run.approved_by_id = None

    write_audit_event(
        db,
        action=AuditAction.RUN_FORCED_TO_REVIEW,
        actor=reviewer,
        target_type="bookkeeping_run",
        target_id=run.id,
        summary=f"{reviewer.email} sent run {run.id} back for human review",
        detail={
            "work_item_ref": run.work_item_ref,
            "reason": (payload.reason[:500] if payload else ""),
        },
        request=request,
    )
    db.commit()
    return RunRead.from_model(run)


@router.post("/work-items/{work_item_id}/rerun", response_model=RunRead)
def rerun(
    work_item_id: int,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> RunRead:
    """Reprocess a work item after a correction (safeguard 4).

    A rerun is a *new* run, not an edit of the old one. The previous run's decisions and
    flags are the record of what happened then, and a reprocess that overwrote them would
    destroy the evidence for work that may already have gone to a client.
    """
    work_item = db.get(WorkItem, work_item_id)
    if work_item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Work item not found")

    try:
        outcome = start_run(db, work_item, triggered_by=reviewer)
    except RunBlocked as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except AIError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
        ) from exc

    write_audit_event(
        db,
        action=AuditAction.AI_RUN_STARTED,
        actor=reviewer,
        target_type="bookkeeping_run",
        target_id=outcome.run.id,
        summary=f"{reviewer.email} reprocessed {work_item.title!r}",
        detail={"work_item_ref": work_item.karbon_key, "rerun": True},
        request=request,
    )
    db.commit()
    return RunRead.from_model(outcome.run)


@router.get("/status")
def automation_status(
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> dict[str, object]:
    """Whether anything is running, and what would stop it."""
    return {
        "paused": settings_service.automation_paused(db),
        "checked_at": datetime.now(UTC).isoformat(),
    }
