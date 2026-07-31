"""AI bookkeeping runs, journal entries, decisions and internal flags (Phase 4).

Nothing here is client-facing. Flags in particular are internal only (spec item 14), and
there is deliberately no endpoint anywhere in this application that sends one anywhere
except to a member of staff.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import RunBlocked, start_run
from app.ai.provider import AIError
from app.core.audit import write_audit_event
from app.core.deps import require_reviewer, require_staff
from app.db import get_db
from app.models.audit import AuditAction
from app.models.rule import MatchField
from app.models.run import (
    AIDecision,
    BookkeepingRun,
    DecisionOrigin,
    FlagStatus,
    JournalEntry,
    ReviewFlag,
    ReviewStatus,
    RunStatus,
)
from app.models.user import User
from app.models.work_item import WorkItem
from app.schemas import (
    AIDecisionRead,
    EntryReviewRequest,
    FlagResolveRequest,
    JournalEntryEditRead,
    JournalEntryRead,
    JournalEntryUpdate,
    ReviewFlagRead,
    RuleFromCorrection,
    RunCreate,
    RunDecisionRequest,
    RunRead,
)
from app.services.entries import EntryEditError, LineInput, edit_entry
from app.services.rules import RuleError, create_rule

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/runs", tags=["bookkeeping runs"])
flags_router = APIRouter(prefix="/api/flags", tags=["review flags"])
entries_router = APIRouter(prefix="/api/journal-entries", tags=["journal entries"])



def _learn_from(
    db: Session,
    payload: RuleFromCorrection | None,
    *,
    actor: User,
    run_id: int | None = None,
    flag_id: int | None = None,
    entry_id: int | None = None,
) -> None:
    """Turn a reviewer's correction into a rule, if they asked for one.

    Spec safeguard 6. Recording the rule in the same request as the correction is what
    makes the learning loop actually happen: a separate step is a step people skip, and a
    correction nobody recorded is one the system will make again next month.
    """
    if payload is None:
        return

    run = db.get(BookkeepingRun, run_id) if run_id else None
    try:
        create_rule(
            db,
            scope=payload.scope,
            match_text=payload.match_text,
            account_name=payload.account_name,
            account_code=payload.account_code,
            match_field=payload.match_field,
            client_ref=run.client_ref if run else "",
            work_item_ref=run.work_item_ref if run else "",
            note=payload.note,
            min_amount=payload.min_amount,
            max_amount=payload.max_amount,
            allocations=[a.model_dump() for a in payload.allocations],
            actor=actor,
            source_run_id=run_id,
            source_flag_id=flag_id,
            source_entry_id=entry_id,
        )
    except RuleError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"The correction was not saved as a rule: {exc}",
        ) from exc


def _run_or_404(db: Session, run_id: int) -> BookkeepingRun:
    run = db.get(BookkeepingRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    return run


@router.get("", response_model=list[RunRead])
def list_runs(
    work_item_ref: str = "",
    client_ref: str = "",
    limit: int = 100,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[RunRead]:
    query = select(BookkeepingRun).order_by(BookkeepingRun.started_at.desc())
    if work_item_ref:
        query = query.where(BookkeepingRun.work_item_ref == work_item_ref)
    if client_ref:
        query = query.where(BookkeepingRun.client_ref == client_ref)
    runs = db.scalars(query.limit(min(limit, 500))).all()
    return [RunRead.from_model(run) for run in runs]


@router.get("/{run_id}", response_model=RunRead)
def get_run(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> RunRead:
    return RunRead.from_model(_run_or_404(db, run_id))


@router.post("", response_model=RunRead, status_code=status.HTTP_201_CREATED)
def create_run(
    payload: RunCreate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> RunRead:
    """Run the engine now, synchronously.

    A run takes minutes, so the scheduled path goes through the worker. This endpoint
    exists for the "process this one now" case, where waiting for the next poll is the
    wrong answer and the operator is sitting in front of the dashboard.
    """
    work_item = db.get(WorkItem, payload.work_item_id)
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
        summary=f"{reviewer.email} ran bookkeeping for {work_item.title!r}",
        detail={"work_item_ref": work_item.karbon_key},
        request=request,
    )
    db.commit()
    return RunRead.from_model(outcome.run)


@router.get("/{run_id}/journal-entries", response_model=list[JournalEntryRead])
def run_entries(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[JournalEntryRead]:
    run = _run_or_404(db, run_id)
    return [JournalEntryRead.from_model(entry) for entry in run.journal_entries]


@router.get("/{run_id}/decisions", response_model=list[AIDecisionRead])
def run_decisions(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[AIDecisionRead]:
    run = _run_or_404(db, run_id)
    return [AIDecisionRead.from_model(decision) for decision in run.decisions]


@router.get("/{run_id}/flags", response_model=list[ReviewFlagRead])
def run_flags(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[ReviewFlagRead]:
    run = _run_or_404(db, run_id)
    return [ReviewFlagRead.from_model(flag) for flag in run.flags]


@router.post("/{run_id}/decision", response_model=RunRead)
def decide_run(
    run_id: int,
    payload: RunDecisionRequest,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> RunRead:
    """Approve or reject a completed run.

    Approval with blocking flags still open is refused. The whole point of a blocking flag
    is that it blocks — an approve button that overrides it would make the flag decorative,
    and the fix for a flag that should not block is to resolve it, which is recorded.
    """
    run = _run_or_404(db, run_id)
    if run.status in {RunStatus.QUEUED, RunStatus.RUNNING}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This run has not finished yet."
        )

    if payload.approve:
        blocking = [
            flag
            for flag in run.flags
            if flag.is_blocking and flag.status is FlagStatus.OPEN
        ]
        if blocking:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"{len(blocking)} blocking flag(s) are still open. Resolve or dismiss "
                    "them before approving this run."
                ),
            )
        run.status = RunStatus.READY
        run.approved_at = datetime.now(UTC)
        run.approved_by_id = reviewer.id
    else:
        run.status = RunStatus.CANCELLED

    write_audit_event(
        db,
        action=AuditAction.RUN_APPROVED if payload.approve else AuditAction.RUN_REJECTED,
        actor=reviewer,
        target_type="bookkeeping_run",
        target_id=run.id,
        summary=(
            f"{reviewer.email} {'approved' if payload.approve else 'rejected'} run {run.id}"
        ),
        detail={"note": payload.note[:500], "work_item_ref": run.work_item_ref},
        request=request,
    )
    db.commit()
    return RunRead.from_model(run)


# --- Journal entries ------------------------------------------------------


@entries_router.get("", response_model=list[JournalEntryRead])
def list_entries(
    run_id: int | None = None,
    review_status: str = "",
    limit: int = 200,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[JournalEntryRead]:
    query = select(JournalEntry).order_by(JournalEntry.id.desc())
    if run_id is not None:
        query = query.where(JournalEntry.run_id == run_id)
    if review_status:
        try:
            query = query.where(JournalEntry.review_status == ReviewStatus(review_status))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown review status {review_status!r}",
            ) from exc
    entries = db.scalars(query.limit(min(limit, 1000))).all()
    return [JournalEntryRead.from_model(entry) for entry in entries]


@entries_router.post("/{entry_id}/review", response_model=JournalEntryRead)
def review_entry(
    entry_id: int,
    payload: EntryReviewRequest,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> JournalEntryRead:
    """Approve or reject one prepared entry.

    Reviewing an entry also stamps its run's decisions as human-approved where they cite
    the same source document — spec safeguard 2 requires each decision to record whether
    it was automatic or human-approved, and leaving that field permanently "automatic"
    after a human signed off would make the audit trail wrong.
    """
    entry = db.get(JournalEntry, entry_id)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Journal entry not found"
        )

    entry.review_status = ReviewStatus.APPROVED if payload.approve else ReviewStatus.REJECTED
    entry.reviewed_by_id = reviewer.id
    entry.reviewed_at = datetime.now(UTC)
    entry.review_note = payload.note

    if payload.approve and entry.source_document_id:
        for decision in db.scalars(
            select(AIDecision).where(
                AIDecision.run_id == entry.run_id,
                AIDecision.source_document_id == entry.source_document_id,
                AIDecision.origin == DecisionOrigin.AUTOMATIC,
            )
        ):
            decision.origin = DecisionOrigin.HUMAN_APPROVED
            decision.reviewed_by_id = reviewer.id
            decision.reviewed_at = datetime.now(UTC)

    write_audit_event(
        db,
        action=AuditAction.JOURNAL_ENTRY_REVIEWED,
        actor=reviewer,
        target_type="journal_entry",
        target_id=entry.id,
        summary=(
            f"{reviewer.email} {'approved' if payload.approve else 'rejected'} "
            f"journal entry {entry.id}"
        ),
        detail={"run_id": entry.run_id, "note": payload.note[:500]},
        request=request,
    )
    _learn_from(
        db, payload.learn, actor=reviewer, run_id=entry.run_id, entry_id=entry.id
    )
    db.commit()
    return JournalEntryRead.from_model(entry)


@entries_router.patch("/{entry_id}", response_model=JournalEntryEditRead)
def edit_journal_entry(
    entry_id: int,
    payload: JournalEntryUpdate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> JournalEntryEditRead:
    """Correct a prepared entry: change an account, an amount, or the lines themselves.

    This is the difference between reviewing the model's work and being stuck with it.
    Approving and rejecting are verdicts on what the model produced; this changes what the
    entry *is*, keeping the date, memo, citation and every line the accountant did not
    touch. What the model originally proposed is preserved on the entry either way.

    Warnings are returned rather than raised where the work is still usable — an entry
    mid-correction that does not yet balance, or an account not on the chart, is something
    to tell the accountant, not a reason to refuse their edit.
    """
    entry = db.get(JournalEntry, entry_id)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Journal entry not found"
        )

    lines = (
        [
            LineInput(
                account_code=line.account_code,
                account_name=line.account_name,
                debit=line.debit,
                credit=line.credit,
                description=line.description,
            )
            for line in payload.lines
        ]
        if payload.lines is not None
        else None
    )

    try:
        outcome = edit_entry(
            db,
            entry,
            actor=reviewer,
            entry_date=payload.entry_date,
            memo=payload.memo,
            lines=lines,
            note=payload.note,
        )
    except EntryEditError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    rule_id: int | None = None
    if payload.save_as_rule is not None:
        # Same path as correcting from a flag: a correction the accountant expects to make
        # again is worth capturing once (spec item 11).
        try:
            rule = create_rule(
                db,
                scope=payload.save_as_rule.scope,
                client_ref=entry.run.client_ref if entry.run else "",
                work_item_ref=entry.run.work_item_ref if entry.run else "",
                match_field=payload.save_as_rule.match_field or MatchField.DESCRIPTION,
                match_text=payload.save_as_rule.match_text,
                account_name=payload.save_as_rule.account_name,
                account_code=payload.save_as_rule.account_code or "",
                note=payload.save_as_rule.note or "",
                min_amount=payload.save_as_rule.min_amount,
                max_amount=payload.save_as_rule.max_amount,
                allocations=[a.model_dump() for a in payload.save_as_rule.allocations],
                actor=reviewer,
                source_run_id=entry.run_id,
                source_entry_id=entry.id,
            )
            rule_id = rule.id
        except RuleError as exc:
            outcome.warnings.append(f"The correction was saved, but the rule was not: {exc}")

    write_audit_event(
        db,
        action=AuditAction.JOURNAL_ENTRY_EDITED,
        actor=reviewer,
        target_type="journal_entry",
        target_id=entry.id,
        summary=f"{reviewer.email} corrected journal entry {entry.id}",
        # Metadata only: account names and amounts stay in the tables that need them and
        # out of the trail that gets exported.
        detail={
            "run_id": entry.run_id,
            "fields": sorted(payload.model_dump(exclude_unset=True).keys() - {"note"}),
            "line_count": len(entry.lines),
            "balances": entry.balances,
            "note": payload.note,
            "rule_id": rule_id,
        },
        request=request,
    )
    db.commit()

    return JournalEntryEditRead(
        entry=JournalEntryRead.from_model(entry),
        warnings=outcome.warnings,
        rule_id=rule_id,
    )


# --- Internal flags -------------------------------------------------------


@flags_router.get("", response_model=list[ReviewFlagRead])
def list_flags(
    run_id: int | None = None,
    open_only: bool = True,
    blocking_only: bool = False,
    limit: int = 200,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[ReviewFlagRead]:
    query = select(ReviewFlag).order_by(ReviewFlag.created_at.desc())
    if run_id is not None:
        query = query.where(ReviewFlag.run_id == run_id)
    if open_only:
        query = query.where(ReviewFlag.status == FlagStatus.OPEN)
    if blocking_only:
        query = query.where(ReviewFlag.is_blocking.is_(True))
    flags = db.scalars(query.limit(min(limit, 1000))).all()
    return [ReviewFlagRead.from_model(flag) for flag in flags]


@flags_router.post("/{flag_id}/resolve", response_model=ReviewFlagRead)
def resolve_flag(
    flag_id: int,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
    payload: FlagResolveRequest = Body(...),
) -> ReviewFlagRead:
    """Resolve or dismiss a flag.

    A resolution note is required either way. "Dismissed" without a reason is
    indistinguishable from "nobody looked", and six months later that distinction is the
    only thing a quality review has to go on.
    """
    flag = db.get(ReviewFlag, flag_id)
    if flag is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flag not found")

    flag.status = FlagStatus.DISMISSED if payload.dismiss else FlagStatus.RESOLVED
    flag.resolution = payload.resolution
    flag.resolved_by_id = reviewer.id
    flag.resolved_at = datetime.now(UTC)

    write_audit_event(
        db,
        action=AuditAction.FLAG_RESOLVED,
        actor=reviewer,
        target_type="review_flag",
        target_id=flag.id,
        summary=(
            f"{reviewer.email} {'dismissed' if payload.dismiss else 'resolved'} "
            f"flag {flag.id}: {flag.title[:120]}"
        ),
        detail={
            "run_id": flag.run_id,
            "kind": flag.kind.value,
            "was_blocking": flag.is_blocking,
        },
        request=request,
    )
    _learn_from(db, payload.learn, actor=reviewer, run_id=flag.run_id, flag_id=flag.id)
    db.commit()
    return ReviewFlagRead.from_model(flag)
