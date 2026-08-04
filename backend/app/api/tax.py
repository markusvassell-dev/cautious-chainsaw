"""The T2 layer: GIFI, Schedule 8, Schedule 1, HST and the rate table.

Read the module docstrings in `app/services/schedule_one.py` and `app/services/cca.py`
before changing anything here. The division they describe — mechanical work automated,
judgement laid out and left to a person — is the whole design, and it is easy to erode one
convenience endpoint at a time.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.core.deps import require_admin, require_reviewer, require_staff
from app.db import get_db
from app.models.account import Account
from app.models.audit import AuditAction
from app.models.client import Client
from app.models.fiscal import FiscalPeriod
from app.models.run import BookkeepingRun
from app.models.tax import CcaPool, HstReturn, ScheduleOneItem, TaxRate
from app.models.user import User
from app.schemas import (
    CcaPoolCreate,
    CcaPoolRead,
    CcaPoolUpdate,
    GifiCodeRead,
    GifiSuggestionRead,
    GifiTrialBalanceRead,
    HstReconciliationRead,
    HstReturnCreate,
    HstReturnRead,
    ScheduleEightRead,
    ScheduleOneConfirm,
    ScheduleOneItemRead,
    ScheduleOneRead,
    ShareholderLoanRead,
    TaxRateRead,
    TaxRateUpsert,
    WorkingTrialBalanceRead,
)
from app.services import gifi as gifi_service
from app.services.cca import (
    COMMON_CLASSES,
    FIRST_YEAR_NOTE,
    create_pool,
    roll_forward,
    schedule_eight,
)
from app.services.schedule_one import (
    BY_KEY,
    confirm,
    hst_reconciliation,
    propose,
    reconciliation,
    shareholder_loan_watch,
)
from app.services.trial_balance import build_working

logger = logging.getLogger(__name__)

gifi_router = APIRouter(prefix="/api/gifi", tags=["gifi"])
cca_router = APIRouter(prefix="/api/clients/{client_ref}/cca", tags=["cca"])
t2_router = APIRouter(prefix="/api/runs/{run_id}", tags=["t2"])
hst_router = APIRouter(prefix="/api/clients/{client_ref}/hst", tags=["hst"])
rates_router = APIRouter(prefix="/api/tax-rates", tags=["tax rates"])


def _run_or_404(db: Session, run_id: int) -> BookkeepingRun:
    run = db.get(BookkeepingRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    return run


def _client_or_404(db: Session, client_ref: str) -> Client:
    client = db.scalar(select(Client).where(Client.client_ref == client_ref))
    if client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    return client


def _period(db: Session, client_ref: str, period_id: int | None) -> FiscalPeriod | None:
    if period_id is None:
        from app.services.fiscal import open_period

        return open_period(db, client_ref)
    period = db.get(FiscalPeriod, period_id)
    if period is None or period.client_ref != client_ref:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Period not found")
    return period


# --- GIFI -----------------------------------------------------------------


@gifi_router.get("/codes", response_model=list[GifiCodeRead])
def list_codes(_: User = Depends(require_staff)) -> list[GifiCodeRead]:
    """The working subset this system knows about.

    Not the complete CRA index — any four-digit code can be entered by hand. See
    `app/services/gifi.py`.
    """
    return [
        GifiCodeRead(code=entry.code, label=entry.label, schedule=entry.schedule)
        for entry in gifi_service.GIFI_CODES
    ]


@gifi_router.get("/suggestions/{client_ref}", response_model=list[GifiSuggestionRead])
def suggestions(
    client_ref: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[GifiSuggestionRead]:
    """Proposed codes for the accounts that do not have one. Never applied automatically."""
    _client_or_404(db, client_ref)
    _, missing = gifi_service.coverage(db, client_ref)

    proposed: list[GifiSuggestionRead] = []
    for account in missing:
        guess = gifi_service.suggest(account)
        if guess is None:
            continue
        proposed.append(
            GifiSuggestionRead(
                account_id=account.id,
                account_code=account.code,
                account_name=account.name,
                current_code=account.gifi_code,
                suggested_code=guess.code,
                suggested_label=guess.label,
            )
        )
    return proposed


@gifi_router.post("/apply/{client_ref}", response_model=int)
def apply_suggestions(
    client_ref: str,
    request: Request,
    mapping: dict[int, str] = Body(...),
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> int:
    """Set GIFI codes on accounts. Returns how many changed.

    Takes an explicit account-id to code mapping rather than "apply all suggestions",
    because the accountant confirming each one is the point.
    """
    _client_or_404(db, client_ref)
    changed = 0
    for account_id, code in mapping.items():
        code = (code or "").strip()
        if code and not gifi_service.is_valid_code(code):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{code!r} is not a GIFI code. GIFI codes are four digits.",
            )
        account = db.get(Account, int(account_id))
        if account is None or account.client_ref != client_ref:
            continue
        if account.gifi_code != code:
            account.gifi_code = code
            changed += 1

    if changed:
        write_audit_event(
            db,
            action=AuditAction.GIFI_MAPPED,
            actor=reviewer,
            target_type="client",
            target_id=client_ref,
            summary=f"Set GIFI codes on {changed} account(s) for {client_ref}",
            detail={"changed": changed},
            request=request,
        )
    db.commit()
    return changed


@t2_router.get("/gifi-trial-balance", response_model=GifiTrialBalanceRead)
def gifi_trial_balance(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> GifiTrialBalanceRead:
    """The adjusted trial balance grouped by GIFI code — what a tax package imports."""
    run = _run_or_404(db, run_id)
    return GifiTrialBalanceRead.from_model(gifi_service.build(db, run))


@t2_router.get("/working-trial-balance", response_model=WorkingTrialBalanceRead)
def working_trial_balance(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> WorkingTrialBalanceRead:
    """Unadjusted, adjustments, adjusted — the year-end working paper.

    Every figure the T2 layer produces comes off this: Schedule 1's candidates, the GIFI
    grouping, both watches. It is served in its own right because "where did that number
    come from" should be answerable on the screen, not only by opening the workbook.
    """
    run = _run_or_404(db, run_id)
    return WorkingTrialBalanceRead.from_model(build_working(db, run, approved_only=True))


# --- Schedule 8 -----------------------------------------------------------


@cca_router.get("", response_model=ScheduleEightRead)
def get_schedule_eight(
    client_ref: str,
    period_id: int | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> ScheduleEightRead:
    _client_or_404(db, client_ref)
    period = _period(db, client_ref, period_id)
    return ScheduleEightRead.from_model(
        schedule_eight(db, client_ref, period), FIRST_YEAR_NOTE
    )


@cca_router.get("/classes")
def list_classes(_: User = Depends(require_staff)) -> list[dict]:
    """Common classes and their rates, offered as defaults. Every rate is editable."""
    return [
        {
            "class_code": entry.code,
            "rate_percent": float(entry.rate_percent),
            "description": entry.description,
        }
        for entry in COMMON_CLASSES
    ]


@cca_router.post("", response_model=CcaPoolRead, status_code=status.HTTP_201_CREATED)
def add_pool(
    client_ref: str,
    payload: CcaPoolCreate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> CcaPoolRead:
    _client_or_404(db, client_ref)
    period = _period(db, client_ref, payload.period_id)

    existing = db.scalar(
        select(CcaPool).where(
            CcaPool.client_ref == client_ref,
            CcaPool.period_id == (period.id if period else None),
            CcaPool.class_code == payload.class_code.strip(),
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Class {payload.class_code} already has a pool for this period.",
        )

    pool = create_pool(
        db,
        client_ref,
        period=period,
        class_code=payload.class_code,
        opening_ucc=payload.opening_ucc,
        additions=payload.additions,
        disposals=payload.disposals,
        rate_percent=payload.rate_percent,
        first_year_factor=payload.first_year_factor,
        description=payload.description,
    )
    write_audit_event(
        db,
        action=AuditAction.CCA_POOL_UPDATED,
        actor=reviewer,
        target_type="cca_pool",
        target_id=pool.id,
        summary=f"Added CCA class {pool.class_code} for {client_ref}",
        detail={"class_code": pool.class_code, "period_id": pool.period_id},
        request=request,
    )
    db.commit()
    return CcaPoolRead.from_model(pool)


@cca_router.patch("/{pool_id}", response_model=CcaPoolRead)
def update_pool(
    client_ref: str,
    pool_id: int,
    payload: CcaPoolUpdate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> CcaPoolRead:
    pool = db.get(CcaPool, pool_id)
    if pool is None or pool.client_ref != client_ref:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pool not found")

    changes = payload.model_dump(exclude_unset=True)
    changes.pop("clear_override", None)
    for field, value in changes.items():
        if value is not None:
            setattr(pool, field, value)
    if payload.clear_override:
        # Explicit, because "null" on a PATCH already means "not supplied".
        pool.claim_override = None

    write_audit_event(
        db,
        action=AuditAction.CCA_POOL_UPDATED,
        actor=reviewer,
        target_type="cca_pool",
        target_id=pool.id,
        summary=f"Updated CCA class {pool.class_code} for {client_ref}",
        detail={"changed": sorted(changes), "claiming": str(pool.cca_claimed)},
        request=request,
    )
    db.commit()
    return CcaPoolRead.from_model(pool)


@cca_router.post("/roll-forward", response_model=ScheduleEightRead)
def roll_pools_forward(
    client_ref: str,
    request: Request,
    from_period_id: int = Body(..., embed=True),
    to_period_id: int = Body(..., embed=True),
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> ScheduleEightRead:
    """Carry each closing UCC into the next year as its opening UCC.

    The most mechanical and most annually-repeated step on a Schedule 8. Pools that already
    exist in the target year are left alone, so running this twice destroys nothing.
    """
    _client_or_404(db, client_ref)
    source = _period(db, client_ref, from_period_id)
    target = _period(db, client_ref, to_period_id)
    if source is None or target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Period not found")

    created = roll_forward(db, client_ref, from_period=source, to_period=target)
    write_audit_event(
        db,
        action=AuditAction.CCA_ROLLED_FORWARD,
        actor=reviewer,
        target_type="client",
        target_id=client_ref,
        summary=f"Rolled {len(created)} CCA pool(s) into {target.label}",
        detail={"created": len(created), "from": source.id, "to": target.id},
        request=request,
    )
    db.commit()
    return ScheduleEightRead.from_model(
        schedule_eight(db, client_ref, target), FIRST_YEAR_NOTE
    )


# --- Schedule 1 -----------------------------------------------------------


def _schedule_one_payload(db: Session, run: BookkeepingRun) -> ScheduleOneRead:
    report = reconciliation(db, run)
    return ScheduleOneRead(
        accounting_income=report.accounting_income,
        additions=report.additions,
        deductions=report.deductions,
        income_for_tax=report.income_for_tax,
        is_complete=report.is_complete,
        status=report.status,
        unconfirmed_count=len(report.unconfirmed),
        items=[
            ScheduleOneItemRead.from_model(
                item, BY_KEY[item.line_key].guidance if item.line_key in BY_KEY else ""
            )
            for item in report.items
        ],
    )


@t2_router.get("/schedule-1", response_model=ScheduleOneRead)
def get_schedule_one(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> ScheduleOneRead:
    return _schedule_one_payload(db, _run_or_404(db, run_id))


@t2_router.post("/schedule-1/propose", response_model=ScheduleOneRead)
def propose_schedule_one(
    run_id: int,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> ScheduleOneRead:
    """Lay out the worksheet and propose what can be proposed from the trial balance.

    Confirmed lines are never touched: re-proposing must not overwrite a person's figure.
    """
    run = _run_or_404(db, run_id)
    propose(db, run, actor=reviewer)
    db.commit()
    return _schedule_one_payload(db, run)


@t2_router.post("/schedule-1/{item_id}/confirm", response_model=ScheduleOneRead)
def confirm_schedule_one_line(
    run_id: int,
    item_id: int,
    request: Request,
    payload: ScheduleOneConfirm = Body(default=ScheduleOneConfirm()),
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> ScheduleOneRead:
    """A person deciding one reconciling item. This is the act the whole design turns on."""
    run = _run_or_404(db, run_id)
    item = db.get(ScheduleOneItem, item_id)
    if item is None or item.run_id != run.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Line not found")

    confirm(db, item, actor=reviewer, amount=payload.amount, note=payload.note)
    write_audit_event(
        db,
        action=AuditAction.SCHEDULE_ONE_CONFIRMED,
        actor=reviewer,
        target_type="schedule_one_item",
        target_id=item.id,
        summary=f"{reviewer.email} confirmed {item.label!r} on run {run.id}",
        # The label and whether it was changed, not the figure: this is client financial
        # data and it lives in the table that needs it.
        detail={
            "run_id": run.id,
            "line_key": item.line_key,
            "amount_changed": payload.amount is not None,
        },
        request=request,
    )
    db.commit()
    return _schedule_one_payload(db, run)


# --- The two watches ------------------------------------------------------


@t2_router.get("/shareholder-loan", response_model=ShareholderLoanRead)
def shareholder_loan(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> ShareholderLoanRead:
    """Whether a shareholder owes the corporation at the period end. Reported, not judged."""
    watch = shareholder_loan_watch(db, _run_or_404(db, run_id))
    return ShareholderLoanRead(
        checked=watch.checked,
        reason=watch.reason,
        summary=watch.summary,
        has_debit_balance=watch.has_debit_balance,
        accounts=watch.accounts,
    )


@t2_router.get("/hst", response_model=HstReconciliationRead)
def hst(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> HstReconciliationRead:
    report = hst_reconciliation(db, _run_or_404(db, run_id))
    return HstReconciliationRead(
        checked=report.checked,
        reason=report.reason,
        summary=report.summary,
        agrees=report.agrees,
        collected_filed=report.collected_filed,
        itc_filed=report.itc_filed,
        net_filed=report.net_filed,
        collected_books=report.collected_books,
        itc_books=report.itc_books,
        net_books=report.net_books,
        difference=report.difference,
        returns=report.returns,
    )


@hst_router.get("", response_model=list[HstReturnRead])
def list_hst_returns(
    client_ref: str,
    period_id: int | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[HstReturn]:
    _client_or_404(db, client_ref)
    period = _period(db, client_ref, period_id)
    return list(
        db.scalars(
            select(HstReturn)
            .where(
                HstReturn.client_ref == client_ref,
                HstReturn.period_id == (period.id if period else None),
            )
            .order_by(HstReturn.period_start)
        )
    )


@hst_router.post("", response_model=HstReturnRead, status_code=status.HTTP_201_CREATED)
def record_hst_return(
    client_ref: str,
    payload: HstReturnCreate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> HstReturn:
    """Record what was filed, so it can be compared with the ledger."""
    _client_or_404(db, client_ref)
    period = _period(db, client_ref, payload.period_id)

    entry = HstReturn(
        client_ref=client_ref,
        period_id=period.id if period else None,
        label=payload.label,
        period_start=payload.period_start,
        period_end=payload.period_end,
        collected_filed=payload.collected_filed,
        itc_filed=payload.itc_filed,
        notes=payload.notes,
    )
    db.add(entry)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.HST_RETURN_RECORDED,
        actor=reviewer,
        target_type="hst_return",
        target_id=entry.id,
        summary=f"Recorded an HST return for {client_ref}",
        detail={"period_id": entry.period_id, "label": entry.label},
        request=request,
    )
    db.commit()
    return entry


# --- Tax rates ------------------------------------------------------------


@rates_router.get("", response_model=list[TaxRateRead])
def list_rates(
    tax_year: int | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[TaxRate]:
    query = select(TaxRate).order_by(
        TaxRate.tax_year.desc(), TaxRate.jurisdiction, TaxRate.kind
    )
    if tax_year is not None:
        query = query.where(TaxRate.tax_year == tax_year)
    return list(db.scalars(query))


@rates_router.put("", response_model=TaxRateRead)
def upsert_rate(
    payload: TaxRateUpsert,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> TaxRate:
    """Set a rate. Admin only — these are firm-wide reference figures.

    Nothing in this system computes a provision from them. They are here so the person
    doing that work has the firm's agreed figures rather than a search engine.
    """
    jurisdiction = payload.jurisdiction.strip().upper()
    existing = db.scalar(
        select(TaxRate).where(
            TaxRate.jurisdiction == jurisdiction,
            TaxRate.tax_year == payload.tax_year,
            TaxRate.kind == payload.kind,
        )
    )
    previous = str(existing.rate_percent) if existing else None

    if existing is None:
        existing = TaxRate(
            jurisdiction=jurisdiction, tax_year=payload.tax_year, kind=payload.kind
        )
        db.add(existing)
    existing.rate_percent = payload.rate_percent
    existing.notes = payload.notes
    existing.updated_by_id = admin.id
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.TAX_RATE_UPDATED,
        actor=admin,
        target_type="tax_rate",
        target_id=existing.id,
        summary=(
            f"{jurisdiction} {payload.tax_year} {payload.kind} rate set to "
            f"{payload.rate_percent}%"
        ),
        detail={"from": previous, "to": str(payload.rate_percent)},
        request=request,
    )
    db.commit()
    return existing
