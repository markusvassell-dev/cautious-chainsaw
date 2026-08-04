"""Accounting income to income for tax purposes, and the two year-end watches.

**This module proposes; it does not conclude.** Whether a particular meal is 50%
deductible, whether a shareholder's loan falls inside the s.15(2) window, whether a fine is
the kind that is denied — these have filing consequences and they are the accountant's to
decide. What a system can honestly do is lay out the standard lines, pull the candidate
figures out of the trial balance with a note saying where each came from, add the column
up, and then wait.

`is_confirmed` is what carries that. A proposed line is a suggestion with an account
reference attached. A confirmed line is the accountant's figure. The reconciliation reports
both totals separately and says how many lines are still unconfirmed, so a half-finished
worksheet can never be mistaken for a finished one.

The two watches at the bottom are the same shape: a **shareholder loan in debit at year
end** and an **HST return that does not agree with the ledger** are both facts worth
surfacing every single year, and neither is a conclusion about anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.account import Account, AccountType
from app.models.fiscal import FiscalPeriod
from app.models.run import BookkeepingRun
from app.models.tax import HstReturn, ScheduleOneItem, TaxRole
from app.models.user import User
from app.services.accounts import chart_for
from app.services.cca import schedule_eight
from app.services.trial_balance import build_working

ZERO = Decimal("0.00")


def money(value: Decimal) -> str:
    """A figure as it would be written on a working paper: 31,400.00.

    Every amount in this module ends up in prose that sits next to a column of formatted
    numbers, and "claiming 31400.00" beside "31,400.00" reads as two different figures at
    a glance. Same separators, same two decimals, everywhere.
    """
    return f"{value:,.2f}"


@dataclass(frozen=True)
class StandardLine:
    key: str
    label: str
    is_addition: bool
    #: The tax role whose accounts supply the candidate figure, where one exists.
    role: TaxRole | None = None
    #: What proportion of the balance is the candidate. Meals are added back at 50%.
    proportion: Decimal = Decimal("1")
    guidance: str = ""


#: The lines that appear on almost every owner-managed T2. Not exhaustive, and not meant
#: to be — a custom line can be added, and several of these will be nil for most clients.
STANDARD_LINES: tuple[StandardLine, ...] = (
    StandardLine(
        key="amortization",
        label="Amortization of tangible and intangible assets",
        is_addition=True,
        role=TaxRole.AMORTIZATION,
        guidance="Book amortization is added back; CCA is deducted below in its place.",
    ),
    StandardLine(
        key="meals_50",
        label="Non-deductible portion of meals and entertainment (50%)",
        is_addition=True,
        role=TaxRole.MEALS_AND_ENTERTAINMENT,
        proportion=Decimal("0.5"),
        guidance=(
            "Half of meals and entertainment is denied under s.67.1. Some meals are not "
            "caught — staff events and amounts billed on to a client among them — so check "
            "the account before confirming."
        ),
    ),
    StandardLine(
        key="club_dues",
        label="Club dues and recreational facilities",
        is_addition=True,
        guidance="Denied under s.18(1)(l).",
    ),
    StandardLine(
        key="life_insurance",
        label="Life insurance premiums",
        is_addition=True,
        guidance="Generally denied unless the policy is assigned as security for a loan.",
    ),
    StandardLine(
        key="penalties_fines",
        label="Penalties and fines",
        is_addition=True,
        role=TaxRole.NON_DEDUCTIBLE,
        guidance="Denied under s.67.6.",
    ),
    StandardLine(
        key="reserves",
        label="Reserves and accruals not deductible for tax",
        is_addition=True,
        guidance="Warranty and general reserves. Specific, quantified accruals may stand.",
    ),
    StandardLine(
        key="other_additions",
        label="Other additions",
        is_addition=True,
    ),
    StandardLine(
        key="cca",
        label="Capital cost allowance (Schedule 8)",
        is_addition=False,
        guidance="Pulled from the Schedule 8 claim, which is the accountant's figure.",
    ),
    StandardLine(
        key="other_deductions",
        label="Other deductions",
        is_addition=False,
    ),
)

BY_KEY: dict[str, StandardLine] = {line.key: line for line in STANDARD_LINES}


def accounting_net_income(db: Session, run: BookkeepingRun) -> Decimal:
    """Net income per the adjusted trial balance: revenue less expenses.

    Positive is a profit. Balances are held debit-positive, so revenue is negative and
    expenses positive, which makes income the negation of their sum.
    """
    working = build_working(db, run, approved_only=True)
    chart = {
        account.code: account
        for account in chart_for(db, run.client_ref, active_only=False)
    }

    total = ZERO
    for line in working.lines:
        account = chart.get(line.account_code)
        kind = account.type if account else line.account_type
        if kind in (AccountType.REVENUE, AccountType.EXPENSE):
            total += line.adjusted_net
    return -total


def _accounts_with(chart: list[Account], role: TaxRole) -> list[Account]:
    return [account for account in chart if account.tax_role is role]


def propose(
    db: Session, run: BookkeepingRun, *, actor: User | None = None
) -> list[ScheduleOneItem]:
    """Create or refresh the worksheet for a run, proposing what can be proposed.

    Every standard line appears, including the ones that come out nil — an accountant
    reading a reconciliation needs to see that meals were considered and were nil, not
    infer it from an absence. Lines somebody has already confirmed are left completely
    alone: re-proposing must never overwrite a person's figure.
    """
    existing = {
        item.line_key: item
        for item in db.scalars(
            select(ScheduleOneItem).where(ScheduleOneItem.run_id == run.id)
        )
    }
    working = build_working(db, run, approved_only=True)
    chart = chart_for(db, run.client_ref, active_only=False)
    balances = {line.account_code: line.adjusted_net for line in working.lines}

    period = db.get(FiscalPeriod, run.fiscal_period_id) if run.fiscal_period_id else None
    schedule = schedule_eight(db, run.client_ref, period)

    items: list[ScheduleOneItem] = []
    for position, standard in enumerate(STANDARD_LINES):
        item = existing.get(standard.key)
        if item is not None and item.is_confirmed:
            items.append(item)
            continue

        amount, basis = _candidate(standard, chart, balances, schedule)

        if item is None:
            item = ScheduleOneItem(
                run_id=run.id,
                line_key=standard.key,
                label=standard.label,
                is_addition=standard.is_addition,
                position=position,
            )
            db.add(item)
        item.amount = amount
        item.basis = basis
        item.proposed_amount = amount
        item.position = position
        items.append(item)

    db.flush()
    return items


def _candidate(
    standard: StandardLine,
    chart: list[Account],
    balances: dict[str, Decimal],
    schedule,
) -> tuple[Decimal, str]:
    """The proposed figure for a standard line, and where it came from."""
    if standard.key == "cca":
        if not schedule.pools:
            return ZERO, "No CCA pools are set up for this period."
        return (
            schedule.cca_claimed,
            f"Schedule 8: {len(schedule.pools)} pool(s), claiming {money(schedule.cca_claimed)}"
            + (" (less than the maximum)" if schedule.claimed_less_than_maximum else ""),
        )

    if standard.role is None:
        return ZERO, "Enter this figure if it applies."

    tagged = _accounts_with(chart, standard.role)
    if not tagged:
        return (
            ZERO,
            f"No account is tagged as {standard.role.value.replace('_', ' ')}. "
            "Tag one on the chart of accounts, or enter the figure by hand.",
        )

    total = sum((balances.get(account.code, ZERO) for account in tagged), ZERO)
    amount = (abs(total) * standard.proportion).quantize(Decimal("0.01"))
    names = ", ".join(account.label for account in tagged[:4])
    proportion = f" × {standard.proportion}" if standard.proportion != Decimal("1") else ""
    return amount, f"{names}{proportion} = {money(amount)}"


#: Marks a basis that has already been rewritten, so confirming twice does not nest one
#: override note inside another.
OVERRIDE_PREFIX = "Entered by hand."


def _override_basis(proposed: Decimal, basis: str) -> str:
    """The basis for a line the accountant confirmed at a different figure.

    The proposal is quoted rather than thrown away — a reviewer needs to see both what
    the system worked out and that a person disagreed with it.
    """
    if basis.startswith(OVERRIDE_PREFIX):
        return basis
    original = basis.strip()
    if not original:
        return f"{OVERRIDE_PREFIX} Nothing was proposed for this line."
    return f"{OVERRIDE_PREFIX} The system proposed {money(proposed)} — {original}"[:400]


@dataclass
class Reconciliation:
    """The worksheet, totalled — with confirmed and unconfirmed kept apart."""

    accounting_income: Decimal
    items: list[ScheduleOneItem] = field(default_factory=list)

    @property
    def additions(self) -> Decimal:
        return sum((item.amount for item in self.items if item.is_addition), ZERO)

    @property
    def deductions(self) -> Decimal:
        return sum((item.amount for item in self.items if not item.is_addition), ZERO)

    @property
    def income_for_tax(self) -> Decimal:
        return self.accounting_income + self.additions - self.deductions

    @property
    def unconfirmed(self) -> list[ScheduleOneItem]:
        """Lines with a figure on them that nobody has confirmed.

        A nil line nobody confirmed is not outstanding work — most of these lines are nil
        for most clients, and demanding confirmation of every zero would train people to
        confirm without looking.
        """
        return [item for item in self.items if not item.is_confirmed and item.amount != ZERO]

    @property
    def is_complete(self) -> bool:
        return not self.unconfirmed

    @property
    def status(self) -> str:
        if self.is_complete:
            return "Every line with a figure on it has been confirmed."
        return (
            f"{len(self.unconfirmed)} line(s) carry a proposed figure nobody has confirmed. "
            "The total below is provisional until they are."
        )


def reconciliation(db: Session, run: BookkeepingRun) -> Reconciliation:
    items = list(
        db.scalars(
            select(ScheduleOneItem)
            .where(ScheduleOneItem.run_id == run.id)
            .order_by(ScheduleOneItem.position, ScheduleOneItem.id)
        )
    )
    return Reconciliation(accounting_income=accounting_net_income(db, run), items=items)


def confirm(
    db: Session,
    item: ScheduleOneItem,
    *,
    actor: User,
    amount: Decimal | None = None,
    note: str = "",
) -> ScheduleOneItem:
    """Record that a person has decided this line.

    Where the confirmed figure differs from the one proposed, the basis is rewritten to
    say so. Leaving the proposal's arithmetic in place beside a different number would
    produce a working paper that contradicts itself — "× 0.5 = 12,000.00" next to a
    column reading 11,500.00 reads as a mistake, and a reviewer cannot tell whether the
    number or the note is the wrong one. The proposal is kept rather than discarded,
    because *that* the accountant took a different view is the part worth reviewing.
    """
    if amount is not None and amount != item.amount:
        proposed = item.proposed_amount if item.proposed_amount is not None else item.amount
        item.basis = _override_basis(proposed, item.basis)
        item.amount = amount
    item.is_confirmed = True
    item.confirmed_by_id = actor.id
    item.confirmed_at = datetime.now(UTC)
    if note:
        item.note = note
    db.flush()
    return item


# --- The two year-end watches ---------------------------------------------


@dataclass
class ShareholderLoanWatch:
    """A shareholder loan in debit at year end, reported rather than characterised."""

    checked: bool = False
    reason: str = ""
    accounts: list[tuple[str, Decimal]] = field(default_factory=list)

    @property
    def has_debit_balance(self) -> bool:
        return bool(self.accounts)

    @property
    def summary(self) -> str:
        if not self.checked:
            return self.reason
        if not self.accounts:
            return "No shareholder loan account is in debit at the period end."
        names = ", ".join(f"{name} {money(amount)}" for name, amount in self.accounts)
        return (
            f"Owing to the corporation at the period end: {names}. Under s.15(2) a loan to "
            "a shareholder is included in their income unless it is repaid within one year "
            "of the end of the corporation's taxation year in which it was made, and s.80.4 "
            "may impute an interest benefit. Whether either applies depends on when the "
            "amounts arose and on the exceptions — check the account's history."
        )


def shareholder_loan_watch(db: Session, run: BookkeepingRun) -> ShareholderLoanWatch:
    """The highest-risk account on an owner-managed balance sheet, checked every year."""
    chart = chart_for(db, run.client_ref, active_only=False)
    tagged = _accounts_with(chart, TaxRole.SHAREHOLDER_LOAN)
    if not tagged:
        return ShareholderLoanWatch(
            reason=(
                "No account is tagged as a shareholder loan. Tag one on the chart of "
                "accounts to have this checked each year."
            )
        )

    working = build_working(db, run, approved_only=True)
    balances = {line.account_code: line.adjusted_net for line in working.lines}

    # Debit-positive: a positive balance means the shareholder owes the corporation, which
    # is the direction that attracts s.15(2).
    owing = [
        (account.label, balances.get(account.code, ZERO))
        for account in tagged
        if balances.get(account.code, ZERO) > ZERO
    ]
    return ShareholderLoanWatch(checked=True, accounts=owing)


@dataclass
class HstReconciliation:
    checked: bool = False
    reason: str = ""
    collected_filed: Decimal = ZERO
    itc_filed: Decimal = ZERO
    collected_books: Decimal = ZERO
    itc_books: Decimal = ZERO
    returns: int = 0

    @property
    def net_filed(self) -> Decimal:
        return self.collected_filed - self.itc_filed

    @property
    def net_books(self) -> Decimal:
        return self.collected_books - self.itc_books

    @property
    def difference(self) -> Decimal:
        return self.net_books - self.net_filed

    @property
    def agrees(self) -> bool:
        return self.difference == ZERO

    @property
    def summary(self) -> str:
        if not self.checked:
            return self.reason
        if self.agrees:
            return f"HST per the books agrees with the {self.returns} return(s) filed."
        return (
            f"HST per the books is {money(self.net_books)} against {money(self.net_filed)} "
            f"filed across {self.returns} return(s) — a difference of "
            f"{money(self.difference)}. Common causes "
            "are a return posted to the wrong period, an unfiled period, or an adjustment "
            "made after filing."
        )


def hst_reconciliation(db: Session, run: BookkeepingRun) -> HstReconciliation:
    """Filed against per books. Standard year-end procedure, entirely mechanical."""
    period = db.get(FiscalPeriod, run.fiscal_period_id) if run.fiscal_period_id else None
    chart = chart_for(db, run.client_ref, active_only=False)
    collected_accounts = _accounts_with(chart, TaxRole.HST_COLLECTED)
    itc_accounts = _accounts_with(chart, TaxRole.HST_INPUT_TAX_CREDIT)

    if not collected_accounts and not itc_accounts:
        return HstReconciliation(
            reason=(
                "No account is tagged as HST collected or as an input tax credit. Tag them "
                "on the chart of accounts to have the returns reconciled."
            )
        )

    filed = list(
        db.scalars(
            select(HstReturn).where(
                HstReturn.client_ref == run.client_ref,
                HstReturn.period_id == (period.id if period else None),
            )
        )
    )
    if not filed:
        return HstReconciliation(
            reason=(
                "No HST returns have been entered for this period. Enter what was filed to "
                "have it compared with the ledger."
            )
        )

    working = build_working(db, run, approved_only=True)
    balances = {line.account_code: line.adjusted_net for line in working.lines}

    # Both are reported as positive figures, whichever side of the ledger they sit on.
    collected_books = abs(
        sum((balances.get(account.code, ZERO) for account in collected_accounts), ZERO)
    )
    itc_books = abs(
        sum((balances.get(account.code, ZERO) for account in itc_accounts), ZERO)
    )

    return HstReconciliation(
        checked=True,
        collected_filed=sum((entry.collected_filed for entry in filed), ZERO),
        itc_filed=sum((entry.itc_filed for entry in filed), ZERO),
        collected_books=collected_books,
        itc_books=itc_books,
        returns=len(filed),
    )
