"""Prior-year variance: which accounts moved enough to be worth looking at.

This answers a different question from the confidence threshold, and conflating the two is
why the system needed both. Confidence is *how sure the model is about a treatment*. This
is *how much an account moved*. A $40 swing the model was 60% sure about is noise; a
$95,000 swing it was 99% sure about is the first thing an accountant looks at, and until
now nothing in the system would have said a word about it.

**Both thresholds have to be exceeded, not either.** A dollar test alone flags every large
account that drifted 1%; a percentage test alone flags every tiny account that happened to
double. The intersection is what "worth my time" actually means. Either test can be turned
off by setting it to zero, because a firm that genuinely wants one of them should be able
to say so.

An account with no prior-year balance cannot have a percentage change, so it is judged on
the dollar test alone and described as new rather than as a variance — those are different
things to an accountant, and the first is usually more interesting.

Comparison is on the **adjusted** balance against the **prior period's closing** balance,
and unlike the opening-balance tie-out it covers revenue and expense accounts too. Those
close to retained earnings and carry nothing forward, which is exactly why they are the
accounts where a year-on-year movement is most worth explaining.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.account import Account, AccountType
from app.models.fiscal import FiscalPeriod
from app.models.run import BookkeepingRun, JournalEntry
from app.models.trial_balance import TrialBalanceKind
from app.services.accounts import chart_for, normalise
from app.services.fiscal import prior_period
from app.services.trial_balance import latest

ZERO = Decimal("0.00")


@dataclass
class VarianceLine:
    """One account's movement, in the sign an accountant reads.

    Balances are held debit-positive internally, which is right for arithmetic and wrong
    for a report: revenue would show as −300,000 falling to −180,000, a *positive* change
    of 120,000, for a year in which sales dropped. So credit-normal accounts — liabilities,
    equity, revenue — are flipped when the line is built, and every figure below reads the
    way it would on a set of financial statements.
    """

    account_code: str
    account_name: str
    current: Decimal
    prior: Decimal
    account_type: AccountType | None = None

    @property
    def change(self) -> Decimal:
        return self.current - self.prior

    @property
    def percent(self) -> Decimal | None:
        """Change as a percentage of the prior balance, or None when there was none."""
        if self.prior == ZERO:
            return None
        return (abs(self.change) / abs(self.prior) * 100).quantize(Decimal("0.1"))

    @property
    def is_new_account(self) -> bool:
        return self.prior == ZERO and self.current != ZERO

    @property
    def disappeared(self) -> bool:
        return self.current == ZERO and self.prior != ZERO


@dataclass
class VarianceReport:
    checked: bool = False
    reason: str = ""
    prior_label: str = ""
    threshold_amount: Decimal = ZERO
    threshold_percent: Decimal = ZERO
    flagged: list[VarianceLine] = field(default_factory=list)
    compared: int = 0

    @property
    def summary(self) -> str:
        if not self.checked:
            return self.reason
        if not self.flagged:
            return (
                f"No account moved more than {self.threshold_amount} and "
                f"{self.threshold_percent}% against {self.prior_label or 'the prior year'} "
                f"({self.compared} accounts compared)."
            )
        return (
            f"{len(self.flagged)} account(s) moved more than {self.threshold_amount} and "
            f"{self.threshold_percent}% against {self.prior_label or 'the prior year'}."
        )


def _balances(
    db: Session,
    client_ref: str,
    period: FiscalPeriod,
    *,
    include_entries: bool = True,
) -> dict[str, Decimal]:
    """Every account's net balance for a period, debit-positive, including P&L accounts.

    Distinct from the tie-out's `_closing_balances`, which deliberately excludes revenue
    and expense. Here they are the point.
    """
    chart = {account.code: account for account in chart_for(db, client_ref, active_only=False)}
    by_name = {normalise(account.name): account for account in chart.values()}
    balances: dict[str, Decimal] = {}

    def add(code: str, name: str, amount: Decimal) -> None:
        account = chart.get(code) or by_name.get(normalise(name))
        key = account.code if account else (code or normalise(name))
        if not key:
            return
        balances[key] = balances.get(key, ZERO) + amount

    unadjusted = latest(db, client_ref, period=period, kind=TrialBalanceKind.CLIENT)
    if unadjusted is not None:
        for line in unadjusted.lines:
            add(line.account_code, line.account_name, line.net)

    if include_entries:
        runs = db.scalars(
            select(BookkeepingRun).where(
                BookkeepingRun.client_ref == client_ref,
                BookkeepingRun.fiscal_period_id == period.id,
            )
        ).all()
        for run in runs:
            for entry in db.scalars(
                select(JournalEntry).where(JournalEntry.run_id == run.id)
            ):
                for line in entry.lines:
                    add(line.account_code, line.account_name, line.debit - line.credit)

    return balances


def _current_balances(db: Session, run: BookkeepingRun) -> dict[str, Decimal]:
    """This run's period: the client's trial balance plus this run's own entries.

    Only *this* run's entries, not every run in the period — the report is about what the
    work in front of the reviewer does to the numbers.
    """
    period = db.get(FiscalPeriod, run.fiscal_period_id) if run.fiscal_period_id else None
    balances = (
        _balances(db, run.client_ref, period, include_entries=False) if period else {}
    )

    chart = {account.code: account for account in chart_for(db, run.client_ref, active_only=False)}
    by_name = {normalise(account.name): account for account in chart.values()}

    for entry in db.scalars(select(JournalEntry).where(JournalEntry.run_id == run.id)):
        for line in entry.lines:
            account = chart.get(line.account_code) or by_name.get(normalise(line.account_name))
            key = account.code if account else (line.account_code or normalise(line.account_name))
            if not key:
                continue
            balances[key] = balances.get(key, ZERO) + (line.debit - line.credit)

    return balances


def compare(
    db: Session,
    run: BookkeepingRun,
    *,
    threshold_amount: Decimal,
    threshold_percent: Decimal,
) -> VarianceReport:
    """Compare this run's adjusted balances to the prior period's."""
    period = db.get(FiscalPeriod, run.fiscal_period_id) if run.fiscal_period_id else None
    if period is None:
        return VarianceReport(
            reason="No fiscal period is set for this run, so there is nothing to compare."
        )

    previous = prior_period(db, period)
    if previous is None:
        return VarianceReport(
            reason=(
                "This is the earliest period held for this client, so there is no prior "
                "year to compare against."
            )
        )

    prior_balances = _balances(db, run.client_ref, previous)
    if not prior_balances:
        return VarianceReport(
            prior_label=previous.label,
            reason=(
                f"No trial balance or entries are held for "
                f"{previous.label or 'the prior period'}, so no comparison is possible."
            ),
        )

    current_balances = _current_balances(db, run)
    chart = {account.code: account for account in chart_for(db, run.client_ref, active_only=False)}

    flagged: list[VarianceLine] = []
    codes = sorted(set(current_balances) | set(prior_balances))
    for code in codes:
        account = chart.get(code)
        # Debit-positive is the internal convention; credit-normal accounts are flipped
        # so the report reads as an accountant expects. See VarianceLine's docstring.
        sign = (
            Decimal("-1")
            if account is not None and not account.is_debit_normal
            else Decimal("1")
        )
        line = VarianceLine(
            account_code=code,
            account_name=_name_for(account, code),
            current=current_balances.get(code, ZERO) * sign,
            prior=prior_balances.get(code, ZERO) * sign,
            account_type=account.type if account else None,
        )
        if _exceeds(line, threshold_amount, threshold_percent):
            flagged.append(line)

    flagged.sort(key=lambda line: abs(line.change), reverse=True)
    return VarianceReport(
        checked=True,
        prior_label=previous.label,
        threshold_amount=threshold_amount,
        threshold_percent=threshold_percent,
        flagged=flagged,
        compared=len(codes),
    )


def _name_for(account: Account | None, code: str) -> str:
    return account.name if account else code


def _exceeds(line: VarianceLine, amount: Decimal, percent: Decimal) -> bool:
    """Both tests, unless one is switched off by being set to zero.

    A new account has no percentage to test, so it is judged on the amount alone —
    otherwise every account opened during the year would slip through unremarked.
    """
    if line.change == ZERO:
        return False

    over_amount = amount <= ZERO or abs(line.change) >= amount
    if not over_amount:
        return False

    if percent <= ZERO:
        return True

    change_percent = line.percent
    if change_percent is None:
        # No prior balance: the percentage test cannot be applied, and the amount test
        # already passed.
        return True
    return change_percent >= percent
