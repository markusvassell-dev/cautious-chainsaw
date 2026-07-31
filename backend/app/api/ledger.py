"""Fiscal periods and the chart of accounts.

Both are client-scoped configuration that an accountant maintains, and both are things
the engine reads before it does any work. They live together because they answer the same
two questions about any figure: *when* does it belong, and *where* does it post.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.audit import write_audit_event
from app.core.deps import require_admin, require_reviewer, require_staff
from app.db import get_db
from app.models.account import Account
from app.models.audit import AuditAction
from app.models.client import Client
from app.models.fiscal import FiscalPeriod
from app.models.trial_balance import TrialBalanceKind
from app.models.user import User
from app.schemas import (
    AccountCreate,
    AccountRead,
    AccountUpdate,
    ChartImportRead,
    FiscalPeriodCreate,
    FiscalPeriodLockRequest,
    FiscalPeriodRead,
    FiscalPeriodUpdate,
    ProposedPeriod,
    TieOutRead,
    TrialBalanceImportRead,
    TrialBalanceRead,
)
from app.services.accounts import ImportResult, chart_for, import_chart
from app.services.fiscal import (
    FiscalPeriodError,
    create_period,
    default_label,
    lock,
    open_period,
    propose_next,
    unlock,
    validate_range,
)
from app.services.trial_balance import (
    TrialBalanceError,
    import_trial_balance,
    latest,
    tie_out,
)
from app.storage import (
    DocumentTooLarge,
    RejectedContent,
    UnsupportedContentType,
    check_content,
    check_content_type,
    hash_stream,
)

logger = logging.getLogger(__name__)

periods_router = APIRouter(prefix="/api/clients/{client_ref}/periods", tags=["fiscal periods"])
accounts_router = APIRouter(prefix="/api/clients/{client_ref}/accounts", tags=["accounts"])


def _client_or_404(db: Session, client_ref: str) -> Client:
    client = db.scalar(select(Client).where(Client.client_ref == client_ref))
    if client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    return client


def _period_or_404(db: Session, client_ref: str, period_id: int) -> FiscalPeriod:
    period = db.get(FiscalPeriod, period_id)
    if period is None or period.client_ref != client_ref:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Period not found")
    return period


# --- Fiscal periods -------------------------------------------------------


@periods_router.get("", response_model=list[FiscalPeriodRead])
def list_periods(
    client_ref: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[FiscalPeriodRead]:
    _client_or_404(db, client_ref)
    periods = db.scalars(
        select(FiscalPeriod)
        .where(FiscalPeriod.client_ref == client_ref)
        .order_by(FiscalPeriod.start_date.desc())
    )
    return [FiscalPeriodRead.from_model(period) for period in periods]


@periods_router.get("/proposed", response_model=ProposedPeriod)
def proposed_period(
    client_ref: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> ProposedPeriod:
    """What the next period probably is — a starting point, not a decision.

    A first year, a changed year end or a wind-up will all differ from this, which is
    exactly why it is proposed for confirmation rather than created automatically.
    """
    client = _client_or_404(db, client_ref)
    suggestion = propose_next(db, client_ref)
    if suggestion is None:
        return ProposedPeriod(
            start_date=None,
            end_date=None,
            label="",
            reason=(
                "No previous period and no fiscal year end set for this client. "
                "Set the year end on the client, or enter the dates by hand."
            ),
        )

    start, end = suggestion
    previous = client.fiscal_year_end
    return ProposedPeriod(
        start_date=start,
        end_date=end,
        label=default_label(start, end),
        reason=(
            f"The day after the last period ended, through the client's year end "
            f"({previous})." if previous else "Twelve months from the day after the last period."
        ),
    )


@periods_router.post("", response_model=FiscalPeriodRead, status_code=status.HTTP_201_CREATED)
def add_period(
    client_ref: str,
    payload: FiscalPeriodCreate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> FiscalPeriodRead:
    _client_or_404(db, client_ref)
    try:
        period = create_period(
            db,
            client_ref,
            start_date=payload.start_date,
            end_date=payload.end_date,
            label=payload.label,
            notes=payload.notes,
        )
    except FiscalPeriodError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    write_audit_event(
        db,
        action=AuditAction.FISCAL_PERIOD_CREATED,
        actor=reviewer,
        target_type="fiscal_period",
        target_id=period.id,
        summary=f"Added period {period.label} for {client_ref}",
        detail={
            "start_date": period.start_date.isoformat(),
            "end_date": period.end_date.isoformat(),
            "days": period.days,
            "short_year": period.is_short_year,
        },
        request=request,
    )
    db.commit()
    return FiscalPeriodRead.from_model(period)


@periods_router.patch("/{period_id}", response_model=FiscalPeriodRead)
def update_period(
    client_ref: str,
    period_id: int,
    payload: FiscalPeriodUpdate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> FiscalPeriodRead:
    period = _period_or_404(db, client_ref, period_id)
    if period.is_locked:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This period is locked. Unlock it before changing its dates.",
        )

    changes = payload.model_dump(exclude_unset=True)
    start = changes.get("start_date", period.start_date)
    end = changes.get("end_date", period.end_date)
    if "start_date" in changes or "end_date" in changes:
        try:
            validate_range(db, client_ref, start, end, exclude_id=period.id)
        except FiscalPeriodError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    for field, value in changes.items():
        setattr(period, field, value)

    write_audit_event(
        db,
        action=AuditAction.FISCAL_PERIOD_UPDATED,
        actor=reviewer,
        target_type="fiscal_period",
        target_id=period.id,
        summary=f"Updated period {period.label} for {client_ref}",
        detail={"changed": sorted(changes)},
        request=request,
    )
    db.commit()
    return FiscalPeriodRead.from_model(period)


@periods_router.post("/{period_id}/lock", response_model=FiscalPeriodRead)
def lock_period(
    client_ref: str,
    period_id: int,
    payload: FiscalPeriodLockRequest,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> FiscalPeriodRead:
    """Close a period to any further posting, by a person or by a run."""
    period = _period_or_404(db, client_ref, period_id)
    lock(db, period, actor=reviewer, note=payload.note)
    write_audit_event(
        db,
        action=AuditAction.FISCAL_PERIOD_LOCKED,
        actor=reviewer,
        target_type="fiscal_period",
        target_id=period.id,
        summary=f"Locked {period.label} for {client_ref}",
        detail={"note": payload.note},
        request=request,
    )
    db.commit()
    return FiscalPeriodRead.from_model(period)


@periods_router.post("/{period_id}/unlock", response_model=FiscalPeriodRead)
def unlock_period(
    client_ref: str,
    period_id: int,
    payload: FiscalPeriodLockRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> FiscalPeriodRead:
    """Reopen a closed period. Admin only, and loudly audited.

    Reopening a year whose return has been filed is a decision with consequences outside
    this system, so it takes an administrator and it leaves a record naming them.
    """
    period = _period_or_404(db, client_ref, period_id)
    if not period.is_locked:
        return FiscalPeriodRead.from_model(period)

    unlock(db, period, note=payload.note)
    write_audit_event(
        db,
        action=AuditAction.FISCAL_PERIOD_UNLOCKED,
        actor=admin,
        target_type="fiscal_period",
        target_id=period.id,
        summary=f"Reopened {period.label} for {client_ref}",
        detail={"note": payload.note},
        request=request,
    )
    db.commit()
    return FiscalPeriodRead.from_model(period)


# --- Chart of accounts ----------------------------------------------------


@accounts_router.get("", response_model=list[AccountRead])
def list_accounts(
    client_ref: str,
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[Account]:
    _client_or_404(db, client_ref)
    return chart_for(db, client_ref, active_only=not include_inactive)


@accounts_router.post("", response_model=AccountRead, status_code=status.HTTP_201_CREATED)
def add_account(
    client_ref: str,
    payload: AccountCreate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> Account:
    _client_or_404(db, client_ref)
    existing = db.scalar(
        select(Account).where(Account.client_ref == client_ref, Account.code == payload.code)
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Account {payload.code} already exists on this chart ({existing.name}).",
        )

    account = Account(client_ref=client_ref, **payload.model_dump())
    db.add(account)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.ACCOUNT_CREATED,
        actor=reviewer,
        target_type="account",
        target_id=account.id,
        summary=f"Added account {account.label} for {client_ref}",
        detail={"code": account.code, "type": account.type.value},
        request=request,
    )
    db.commit()
    return account


@accounts_router.patch("/{account_id}", response_model=AccountRead)
def update_account(
    client_ref: str,
    account_id: int,
    payload: AccountUpdate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> Account:
    account = db.get(Account, account_id)
    if account is None or account.client_ref != client_ref:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")

    changes = payload.model_dump(exclude_unset=True)
    if "code" in changes and changes["code"] != account.code:
        clash = db.scalar(
            select(Account).where(
                Account.client_ref == client_ref,
                Account.code == changes["code"],
                Account.id != account.id,
            )
        )
        if clash is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Account {changes['code']} already exists on this chart.",
            )

    for field, value in changes.items():
        setattr(account, field, value)

    deactivated = changes.get("is_active") is False
    write_audit_event(
        db,
        action=AuditAction.ACCOUNT_DEACTIVATED if deactivated else AuditAction.ACCOUNT_UPDATED,
        actor=reviewer,
        target_type="account",
        target_id=account.id,
        summary=f"{'Deactivated' if deactivated else 'Updated'} account {account.label}",
        detail={"changed": sorted(changes)},
        request=request,
    )
    db.commit()
    return account


@accounts_router.post("/import", response_model=ChartImportRead)
def import_accounts(
    client_ref: str,
    request: Request,
    file: UploadFile = File(...),
    deactivate_missing: bool = Form(default=False),
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> ChartImportRead:
    """Import a chart of accounts from a spreadsheet exported by the bookkeeping package.

    Re-importing is the expected way to pick up new accounts: rows match on code, so the
    accounts existing entries point at keep their identity.
    """
    _client_or_404(db, client_ref)
    settings = get_settings()

    try:
        content_type = check_content_type(file.content_type or "")
        _, size, data = hash_stream(file.file, settings.max_document_size_bytes)
        check_content(data, content_type)
    except (DocumentTooLarge, UnsupportedContentType, RejectedContent) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if size == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The file is empty.")

    result: ImportResult = import_chart(
        db,
        client_ref,
        data,
        filename=file.filename or "",
        deactivate_missing=deactivate_missing,
    )

    if result.total == 0 and result.warnings:
        # Nothing imported and something to say about why — that is a failed import, and
        # reporting it as a success with zero rows would be misleading.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=" ".join(result.warnings)
        )

    write_audit_event(
        db,
        action=AuditAction.CHART_IMPORTED,
        actor=reviewer,
        target_type="client",
        target_id=client_ref,
        summary=f"Imported {result.total} account(s) for {client_ref}",
        detail={
            "created": result.created,
            "updated": result.updated,
            "unchanged": result.unchanged,
            "filename": file.filename or "",
        },
        request=request,
    )
    db.commit()

    return ChartImportRead(
        created=result.created,
        updated=result.updated,
        unchanged=result.unchanged,
        total=result.total,
        skipped=result.skipped,
        warnings=result.warnings,
    )


# --- Trial balance --------------------------------------------------------

trial_balance_router = APIRouter(
    prefix="/api/clients/{client_ref}/trial-balance", tags=["trial balance"]
)


def _period_for(db: Session, client_ref: str, period_id: int | None) -> FiscalPeriod | None:
    if period_id is None:
        return open_period(db, client_ref)
    return _period_or_404(db, client_ref, period_id)


@trial_balance_router.post("/import", response_model=TrialBalanceImportRead)
def import_trial_balance_file(
    client_ref: str,
    request: Request,
    file: UploadFile = File(...),
    period_id: int | None = Form(default=None),
    kind: TrialBalanceKind = Form(default=TrialBalanceKind.CLIENT),
    label: str = Form(default=""),
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> TrialBalanceImportRead:
    """Import the client's trial balance for a period.

    `client` is the unadjusted balances at the period end — the left-hand column of the
    year-end working paper. `opening` is the balances at the period *start*, needed only
    when the prior year is not held in this system; where it is, the prior period's
    adjusted balances are used instead of anything retyped.
    """
    _client_or_404(db, client_ref)
    settings = get_settings()
    period = _period_for(db, client_ref, period_id)

    try:
        content_type = check_content_type(file.content_type or "")
        _, size, data = hash_stream(file.file, settings.max_document_size_bytes)
        check_content(data, content_type)
    except (DocumentTooLarge, UnsupportedContentType, RejectedContent) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if size == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The file is empty.")

    try:
        trial_balance, warnings = import_trial_balance(
            db,
            client_ref,
            data,
            period=period,
            kind=kind,
            filename=file.filename or "",
            label=label,
            actor=reviewer,
        )
    except TrialBalanceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    write_audit_event(
        db,
        action=AuditAction.TRIAL_BALANCE_IMPORTED,
        actor=reviewer,
        target_type="trial_balance",
        target_id=trial_balance.id,
        summary=f"Imported a {kind.value} trial balance for {client_ref}",
        # Counts and totals only. Account balances are client financial data and stay in
        # the table that needs them, out of the trail that gets exported.
        detail={
            "kind": kind.value,
            "period_id": period.id if period else None,
            "line_count": len(trial_balance.lines),
            "balances": trial_balance.balances,
            "filename": file.filename or "",
        },
        request=request,
    )
    db.commit()

    return TrialBalanceImportRead(
        trial_balance=TrialBalanceRead.from_model(trial_balance), warnings=warnings
    )


@trial_balance_router.get("", response_model=TrialBalanceRead | None)
def get_trial_balance(
    client_ref: str,
    period_id: int | None = None,
    kind: TrialBalanceKind = TrialBalanceKind.CLIENT,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> TrialBalanceRead | None:
    _client_or_404(db, client_ref)
    period = _period_for(db, client_ref, period_id)
    found = latest(db, client_ref, period=period, kind=kind)
    return TrialBalanceRead.from_model(found) if found else None


@trial_balance_router.get("/tie-out", response_model=TieOutRead)
def opening_tie_out(
    client_ref: str,
    period_id: int | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> TieOutRead:
    """Whether this period's opening balances agree with the prior period's close."""
    _client_or_404(db, client_ref)
    period = _period_for(db, client_ref, period_id)
    return TieOutRead.from_model(tie_out(db, client_ref, period))
