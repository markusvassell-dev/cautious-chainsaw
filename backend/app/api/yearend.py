"""Standard year-end entries, file sign-off, and the prior-year variance report.

The three things an accountant does around a finished run that are not "look at what the
model produced": add the entries the model could never have known about, check what moved
against last year, and put names on the file.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.core.deps import require_reviewer, require_staff
from app.db import get_db
from app.models.audit import AuditAction
from app.models.entry_template import EntryTemplate
from app.models.run import BookkeepingRun
from app.models.user import User
from app.schemas import (
    EntryTemplateCreate,
    EntryTemplateRead,
    EntryTemplateUpdate,
    JournalEntryRead,
    SignOffRead,
    SignOffRequest,
    TemplateApplyRead,
    TemplateApplyRequest,
    VarianceReportRead,
)
from app.services.clients import effective_settings
from app.services.sign_off import SignOffError, for_run, sign, withdraw
from app.services.templates import LineDraft, TemplateError, apply, available, create, update
from app.services.variance import compare

logger = logging.getLogger(__name__)

templates_router = APIRouter(prefix="/api/entry-templates", tags=["year-end entries"])
sign_off_router = APIRouter(prefix="/api/runs/{run_id}/sign-off", tags=["sign-off"])
variance_router = APIRouter(prefix="/api/runs/{run_id}/variance", tags=["variance"])


def _run_or_404(db: Session, run_id: int) -> BookkeepingRun:
    run = db.get(BookkeepingRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    return run


def _template_or_404(db: Session, template_id: int) -> EntryTemplate:
    template = db.get(EntryTemplate, template_id)
    if template is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found")
    return template


def _drafts(lines) -> list[LineDraft]:
    return [
        LineDraft(
            account_code=line.account_code,
            account_name=line.account_name,
            debit=line.debit,
            credit=line.credit,
            description=line.description,
        )
        for line in lines
    ]


# --- Standard year-end entries --------------------------------------------


@templates_router.get("", response_model=list[EntryTemplateRead])
def list_templates(
    client_ref: str = "",
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[EntryTemplateRead]:
    """Templates for a client (its own plus the firm-wide set), or every template."""
    if client_ref:
        return [EntryTemplateRead.from_model(item) for item in available(db, client_ref)]
    everything = db.scalars(select(EntryTemplate).order_by(EntryTemplate.name)).all()
    return [EntryTemplateRead.from_model(item) for item in everything]


@templates_router.post("", response_model=EntryTemplateRead, status_code=status.HTTP_201_CREATED)
def create_template(
    payload: EntryTemplateCreate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> EntryTemplateRead:
    try:
        template = create(
            db,
            name=payload.name,
            scope=payload.scope,
            client_ref=payload.client_ref,
            lines=_drafts(payload.lines),
            description=payload.description,
            memo=payload.memo,
            actor=reviewer,
        )
    except TemplateError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    write_audit_event(
        db,
        action=AuditAction.ENTRY_TEMPLATE_CREATED,
        actor=reviewer,
        target_type="entry_template",
        target_id=template.id,
        summary=f"Created the standard entry {template.name!r}",
        detail={
            "scope": template.scope.value,
            "client_ref": template.client_ref,
            "line_count": len(template.lines),
        },
        request=request,
    )
    db.commit()
    return EntryTemplateRead.from_model(template)


@templates_router.patch("/{template_id}", response_model=EntryTemplateRead)
def update_template(
    template_id: int,
    payload: EntryTemplateUpdate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> EntryTemplateRead:
    template = _template_or_404(db, template_id)
    changes = payload.model_dump(exclude_unset=True)
    try:
        update(
            db,
            template,
            lines=_drafts(payload.lines) if payload.lines is not None else None,
            name=payload.name,
            description=payload.description,
            memo=payload.memo,
            is_active=payload.is_active,
        )
    except TemplateError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    write_audit_event(
        db,
        action=AuditAction.ENTRY_TEMPLATE_UPDATED,
        actor=reviewer,
        target_type="entry_template",
        target_id=template.id,
        summary=f"Updated the standard entry {template.name!r}",
        detail={"changed": sorted(changes)},
        request=request,
    )
    db.commit()
    return EntryTemplateRead.from_model(template)


@templates_router.post("/{template_id}/apply", response_model=TemplateApplyRead)
def apply_template(
    template_id: int,
    payload: TemplateApplyRequest,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> TemplateApplyRead:
    """Add this standard entry to a run, as a pending journal entry.

    It arrives as an ordinary entry — same review, same editing, same balance check — so
    a template that leaves amounts blank produces an entry the accountant fills in rather
    than a special case anybody has to handle.
    """
    template = _template_or_404(db, template_id)
    run = _run_or_404(db, payload.run_id)

    try:
        outcome = apply(db, template, run, actor=reviewer, entry_date=payload.entry_date)
    except TemplateError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    write_audit_event(
        db,
        action=AuditAction.ENTRY_TEMPLATE_APPLIED,
        actor=reviewer,
        target_type="entry_template",
        target_id=template.id,
        summary=f"Applied {template.name!r} to run {run.id}",
        detail={
            "run_id": run.id,
            "entry_id": outcome.entry.id,
            "line_count": len(outcome.entry.lines),
            "balances": outcome.entry.balances,
        },
        request=request,
    )
    db.commit()
    return TemplateApplyRead(
        entry=JournalEntryRead.from_model(outcome.entry), warnings=outcome.warnings
    )


# --- Prior-year variance --------------------------------------------------


@variance_router.get("", response_model=VarianceReportRead)
def variance_report(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> VarianceReportRead:
    """Which accounts moved enough against last year to be worth a look.

    Thresholds resolve per client, then firm-wide — the same way the confidence threshold
    does, and for the same reason: a $1,000 swing means nothing to one client and a whole
    quarter to another.
    """
    run = _run_or_404(db, run_id)
    resolved = effective_settings(db, run.client_ref)
    return VarianceReportRead.from_model(
        compare(
            db,
            run,
            threshold_amount=resolved.variance_threshold_amount,
            threshold_percent=resolved.variance_threshold_percent,
        )
    )


# --- File sign-off --------------------------------------------------------


@sign_off_router.get("", response_model=list[SignOffRead])
def list_sign_offs(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[SignOffRead]:
    run = _run_or_404(db, run_id)
    return [SignOffRead.from_model(item) for item in for_run(db, run)]


@sign_off_router.post("", response_model=list[SignOffRead])
def add_sign_off(
    run_id: int,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
    payload: SignOffRequest = Body(...),
) -> list[SignOffRead]:
    """Sign this file in one capacity."""
    run = _run_or_404(db, run_id)
    try:
        sign(db, run, role=payload.role, actor=reviewer, note=payload.note)
    except SignOffError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    write_audit_event(
        db,
        action=AuditAction.FILE_SIGNED,
        actor=reviewer,
        target_type="bookkeeping_run",
        target_id=run.id,
        summary=f"{reviewer.email} signed run {run.id} as {payload.role.value}",
        detail={"role": payload.role.value, "note": payload.note[:200]},
        request=request,
    )
    db.commit()
    return [SignOffRead.from_model(item) for item in for_run(db, run)]


@sign_off_router.delete("/{role}", response_model=list[SignOffRead])
def remove_sign_off(
    run_id: int,
    role: str,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> list[SignOffRead]:
    """Withdraw a sign-off. Only the person who signed, or an administrator."""
    from app.models.sign_off import SignOffRole

    run = _run_or_404(db, run_id)
    try:
        parsed = SignOffRole(role)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"{role!r} is not a capacity."
        ) from exc

    try:
        removed = withdraw(db, run, role=parsed, actor=reviewer)
    except SignOffError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    if removed:
        write_audit_event(
            db,
            action=AuditAction.FILE_SIGN_OFF_WITHDRAWN,
            actor=reviewer,
            target_type="bookkeeping_run",
            target_id=run.id,
            summary=f"{reviewer.email} withdrew the {parsed.value} sign-off on run {run.id}",
            detail={"role": parsed.value},
            request=request,
        )
    db.commit()
    return [SignOffRead.from_model(item) for item in for_run(db, run)]
