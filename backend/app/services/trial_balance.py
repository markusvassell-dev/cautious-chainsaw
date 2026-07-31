"""Importing a trial balance, working it, and tying it back to last year.

Three jobs:

**Import.** Read a TB out of whatever the client's bookkeeping package exported. Debits
and credits may be two columns or one signed column, and both are common, so both are
handled.

**Work it.** Unadjusted (per the client) plus the adjusting entries this system prepared
equals adjusted. That table is the year-end working paper, and it is computed on demand
rather than stored — a saved total is a total that can quietly stop agreeing with the
lines it came from.

**Tie it out.** This year's opening balances must equal last year's closing balances. If
they do not, everything downstream is wrong, and it is wrong before anybody looks at a
single receipt. The check is arithmetic, it is cheap, and it is the first thing an
accountant does — which is exactly why it should not depend on anybody remembering to.

Balance sheet accounts carry forward; revenue and expense accounts close to retained
earnings. So the tie-out compares balance sheet accounts individually, and treats the
income statement as having closed to nil. That is what "opening balances" means.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.extraction import extract_bytes
from app.models.account import AccountType
from app.models.fiscal import FiscalPeriod
from app.models.run import BookkeepingRun, JournalEntry, ReviewStatus
from app.models.trial_balance import TrialBalance, TrialBalanceKind, TrialBalanceLine
from app.models.user import User
from app.services.accounts import chart_for, normalise, resolve
from app.services.fiscal import prior_period

CENT = Decimal("0.01")
ZERO = Decimal("0.00")

_CODE_HEADERS = ("code", "account code", "account no", "account number", "acct", "number", "no")
_NAME_HEADERS = ("name", "account name", "account", "description", "title")
_DEBIT_HEADERS = ("debit", "dr", "debits")
_CREDIT_HEADERS = ("credit", "cr", "credits")
_BALANCE_HEADERS = ("balance", "amount", "net", "closing balance", "ending balance")

_NOT_NUMBER = re.compile(r"[^0-9.\-]")


class TrialBalanceError(ValueError):
    """A trial balance could not be read or stored."""


def parse_amount(text: str) -> Decimal:
    """Read a money cell, tolerating the ways a package writes a negative.

    `(1,234.56)` is accounting's negative and appears in almost every export; a trailing
    minus and a leading minus both turn up too. An unreadable cell is zero rather than an
    exception — one bad row must not lose the other four hundred.
    """
    raw = (text or "").strip()
    if not raw:
        return ZERO

    negative = raw.startswith("(") and raw.endswith(")")
    if raw.endswith("-") and not raw.startswith("-"):
        negative, raw = True, raw[:-1]

    cleaned = _NOT_NUMBER.sub("", raw).replace("-", "" if negative else "-", 1)
    if cleaned in ("", "-", "."):
        return ZERO
    try:
        amount = Decimal(cleaned).quantize(CENT)
    except (InvalidOperation, ValueError):
        return ZERO
    return -amount if negative else amount


def _header_index(headers: list[str], aliases: tuple[str, ...]) -> int | None:
    cleaned = [normalise(header) for header in headers]
    for alias in aliases:
        if alias in cleaned:
            return cleaned.index(alias)
    for alias in aliases:
        for index, header in enumerate(cleaned):
            if alias in header:
                return index
    return None


@dataclass
class ParsedLine:
    code: str
    name: str
    debit: Decimal
    credit: Decimal


def parse_trial_balance(data: bytes, filename: str = "") -> tuple[list[ParsedLine], list[str]]:
    """Read a trial balance out of a spreadsheet. Returns (lines, warnings)."""
    content = extract_bytes(data, filename=filename)
    warnings: list[str] = []

    tables = [table for table in content.tables if table.rows]
    if not tables:
        return [], ["Could not read any table out of that file."]

    table = max(tables, key=lambda candidate: len(candidate.rows))
    rows = [row for row in table.rows if any(cell.strip() for cell in row)]
    if len(rows) < 2:
        return [], ["The file has no data rows under its headings."]

    headers = rows[0]
    code_at = _header_index(headers, _CODE_HEADERS)
    name_at = _header_index(headers, _NAME_HEADERS)
    debit_at = _header_index(headers, _DEBIT_HEADERS)
    credit_at = _header_index(headers, _CREDIT_HEADERS)
    balance_at = _header_index(headers, _BALANCE_HEADERS)

    if code_at is None and name_at is None:
        return [], [
            "Could not find an account code or name column. Found: "
            + ", ".join(header for header in headers if header.strip())
        ]
    if debit_at is None and credit_at is None and balance_at is None:
        return [], [
            "Could not find a debit/credit pair or a balance column. Found: "
            + ", ".join(header for header in headers if header.strip())
        ]

    signed = debit_at is None and credit_at is None
    if signed:
        warnings.append(
            "The file has a single balance column, so debits were taken as positive and "
            "credits as negative. Check the totals below agree with the client's own."
        )

    def cell(row: list[str], index: int | None) -> str:
        if index is None or index >= len(row):
            return ""
        return row[index].strip()

    lines: list[ParsedLine] = []
    for row in rows[1:]:
        code = cell(row, code_at)
        name = cell(row, name_at)
        if not code and not name:
            continue
        # Skip the total row a package appends: it has amounts but no account.
        if not code and normalise(name) in ("total", "totals", "grand total"):
            continue

        if signed:
            net = parse_amount(cell(row, balance_at))
            debit, credit = (net, ZERO) if net >= 0 else (ZERO, -net)
        else:
            debit = parse_amount(cell(row, debit_at))
            credit = parse_amount(cell(row, credit_at))
            # A negative debit is a credit. Some packages write it that way.
            if debit < 0:
                credit, debit = credit - debit, ZERO
            if credit < 0:
                debit, credit = debit - credit, ZERO

        if debit == ZERO and credit == ZERO:
            continue
        lines.append(
            ParsedLine(
                code=code[:60], name=(name or code)[:300], debit=debit, credit=credit
            )
        )

    return lines, warnings


def import_trial_balance(
    db: Session,
    client_ref: str,
    data: bytes,
    *,
    period: FiscalPeriod | None = None,
    kind: TrialBalanceKind = TrialBalanceKind.CLIENT,
    filename: str = "",
    label: str = "",
    actor: User | None = None,
) -> tuple[TrialBalance, list[str]]:
    """Store a trial balance, replacing any previous one of the same kind for the period.

    Replacing rather than accumulating: a client who re-sends their TB is correcting it,
    not adding a second one, and two trial balances for one period would leave every
    downstream figure ambiguous.
    """
    lines, warnings = parse_trial_balance(data, filename)
    if not lines:
        raise TrialBalanceError(
            " ".join(warnings) or "No usable rows were found in that file."
        )

    existing = db.scalars(
        select(TrialBalance).where(
            TrialBalance.client_ref == client_ref,
            TrialBalance.period_id == (period.id if period else None),
            TrialBalance.kind == kind,
        )
    ).all()
    for old in existing:
        db.delete(old)
    db.flush()

    trial_balance = TrialBalance(
        client_ref=client_ref,
        period_id=period.id if period else None,
        kind=kind,
        label=label or (period.label if period else ""),
        source_filename=filename[:400],
        imported_by_id=actor.id if actor else None,
    )

    chart = chart_for(db, client_ref)
    unmatched: list[str] = []
    for line in lines:
        match = resolve(chart, line.code, line.name) if chart else None
        if chart and match is None:
            unmatched.append(" ".join(part for part in (line.code, line.name) if part))
        trial_balance.lines.append(
            TrialBalanceLine(
                account_code=match.code if match else line.code,
                account_name=match.name if match else line.name,
                debit=line.debit,
                credit=line.credit,
            )
        )

    db.add(trial_balance)
    db.flush()

    if not trial_balance.balances:
        warnings.append(
            f"This trial balance does not balance: debits {trial_balance.total_debit}, "
            f"credits {trial_balance.total_credit}, out by {trial_balance.out_by}."
        )
    if unmatched:
        shown = ", ".join(sorted(set(unmatched))[:10])
        warnings.append(
            f"{len(set(unmatched))} account(s) are not on this client's chart: {shown}"
            f"{'…' if len(set(unmatched)) > 10 else ''}. Import the chart first, or add them."
        )

    return trial_balance, warnings


def latest(
    db: Session,
    client_ref: str,
    *,
    period: FiscalPeriod | None,
    kind: TrialBalanceKind,
) -> TrialBalance | None:
    return db.scalars(
        select(TrialBalance)
        .where(
            TrialBalance.client_ref == client_ref,
            TrialBalance.period_id == (period.id if period else None),
            TrialBalance.kind == kind,
        )
        .order_by(TrialBalance.imported_at.desc())
    ).first()


# --- The working trial balance -------------------------------------------


@dataclass
class WorkingLine:
    """One row of the year-end working paper."""

    account_code: str
    account_name: str
    account_type: AccountType | None
    unadjusted_debit: Decimal = ZERO
    unadjusted_credit: Decimal = ZERO
    adjustment_debit: Decimal = ZERO
    adjustment_credit: Decimal = ZERO

    @property
    def adjusted_net(self) -> Decimal:
        """Debit-positive net of everything."""
        return (
            self.unadjusted_debit
            - self.unadjusted_credit
            + self.adjustment_debit
            - self.adjustment_credit
        )

    @property
    def adjusted_debit(self) -> Decimal:
        net = self.adjusted_net
        return net if net > 0 else ZERO

    @property
    def adjusted_credit(self) -> Decimal:
        net = self.adjusted_net
        return -net if net < 0 else ZERO

    @property
    def was_adjusted(self) -> bool:
        return bool(self.adjustment_debit or self.adjustment_credit)


@dataclass
class WorkingTrialBalance:
    lines: list[WorkingLine] = field(default_factory=list)
    has_unadjusted: bool = False
    notes: list[str] = field(default_factory=list)

    def _total(self, attribute: str) -> Decimal:
        return sum((getattr(line, attribute) for line in self.lines), ZERO)

    @property
    def unadjusted_debit(self) -> Decimal:
        return self._total("unadjusted_debit")

    @property
    def unadjusted_credit(self) -> Decimal:
        return self._total("unadjusted_credit")

    @property
    def adjustment_debit(self) -> Decimal:
        return self._total("adjustment_debit")

    @property
    def adjustment_credit(self) -> Decimal:
        return self._total("adjustment_credit")

    @property
    def adjusted_debit(self) -> Decimal:
        return self._total("adjusted_debit")

    @property
    def adjusted_credit(self) -> Decimal:
        return self._total("adjusted_credit")

    @property
    def balances(self) -> bool:
        return self.adjusted_debit == self.adjusted_credit

    @property
    def out_by(self) -> Decimal:
        return self.adjusted_debit - self.adjusted_credit


def build_working(
    db: Session,
    run: BookkeepingRun,
    *,
    approved_only: bool = False,
) -> WorkingTrialBalance:
    """Unadjusted + adjustments = adjusted, per account.

    `approved_only` exists because the package generated for upload should reflect the
    entries a reviewer has actually accepted, while the one on screen during review should
    show everything proposed. Both are legitimate views of the same run, so which one is
    wanted is the caller's decision rather than a hidden default.
    """
    period = db.get(FiscalPeriod, run.fiscal_period_id) if run.fiscal_period_id else None
    unadjusted = latest(db, run.client_ref, period=period, kind=TrialBalanceKind.CLIENT)

    chart = {account.code: account for account in chart_for(db, run.client_ref)}
    by_name = {normalise(account.name): account for account in chart.values()}

    working: dict[str, WorkingLine] = {}
    notes: list[str] = []

    def row_for(code: str, name: str) -> WorkingLine:
        account = chart.get(code) or by_name.get(normalise(name))
        key = account.code if account else (code or normalise(name))
        if key not in working:
            working[key] = WorkingLine(
                account_code=account.code if account else code,
                account_name=account.name if account else name,
                account_type=account.type if account else None,
            )
        return working[key]

    if unadjusted is not None:
        for line in unadjusted.lines:
            row = row_for(line.account_code, line.account_name)
            row.unadjusted_debit += line.debit
            row.unadjusted_credit += line.credit

    entries = db.scalars(select(JournalEntry).where(JournalEntry.run_id == run.id)).all()
    if approved_only:
        entries = [entry for entry in entries if entry.review_status is ReviewStatus.APPROVED]

    for entry in entries:
        for line in entry.lines:
            row = row_for(line.account_code, line.account_name)
            row.adjustment_debit += line.debit
            row.adjustment_credit += line.credit

    if unadjusted is None:
        notes.append(
            "No client trial balance has been imported for this period, so the adjusted "
            "column shows the adjusting entries alone. Import the client's trial balance "
            "to produce a working paper that reconciles to their books."
        )

    # Unmatched accounts sort last: they need attention, and burying them among the
    # numbered ones is how they get missed.
    ordered = sorted(
        working.values(), key=lambda row: (row.account_code or "zzz", row.account_name)
    )
    return WorkingTrialBalance(
        lines=ordered, has_unadjusted=unadjusted is not None, notes=notes
    )


# --- Tying this year's opening back to last year --------------------------


@dataclass
class TieOutLine:
    account_code: str
    account_name: str
    opening: Decimal
    prior_closing: Decimal

    @property
    def difference(self) -> Decimal:
        return self.opening - self.prior_closing


@dataclass
class TieOut:
    """Whether this period's opening balances agree with last year's close."""

    checked: bool
    agrees: bool = False
    reason: str = ""
    differences: list[TieOutLine] = field(default_factory=list)
    total_difference: Decimal = ZERO
    prior_label: str = ""

    @property
    def summary(self) -> str:
        if not self.checked:
            return self.reason
        if self.agrees:
            return f"Opening balances agree with {self.prior_label or 'the prior period'}."
        return (
            f"{len(self.differences)} account(s) do not agree with "
            f"{self.prior_label or 'the prior period'}; out by {self.total_difference}."
        )


def _closing_balances(db: Session, client_ref: str, period: FiscalPeriod) -> dict[str, Decimal]:
    """Balance sheet balances carried out of a period, debit-positive.

    Unadjusted balances plus every adjusting entry from every run in that period. Revenue
    and expense accounts are excluded: they close to retained earnings, so they carry
    nothing forward, and comparing them to a nil opening balance would report a difference
    for every profitable account in the ledger.
    """
    chart = {account.code: account for account in chart_for(db, client_ref, active_only=False)}
    by_name = {normalise(account.name): account for account in chart.values()}
    balances: dict[str, Decimal] = {}

    def add(code: str, name: str, amount: Decimal) -> None:
        account = chart.get(code) or by_name.get(normalise(name))
        if account is None or account.closes_to_retained_earnings:
            return
        balances[account.code] = balances.get(account.code, ZERO) + amount

    unadjusted = latest(db, client_ref, period=period, kind=TrialBalanceKind.CLIENT)
    if unadjusted is not None:
        for line in unadjusted.lines:
            add(line.account_code, line.account_name, line.net)

    runs = db.scalars(
        select(BookkeepingRun).where(
            BookkeepingRun.client_ref == client_ref,
            BookkeepingRun.fiscal_period_id == period.id,
        )
    ).all()
    for run in runs:
        for entry in db.scalars(select(JournalEntry).where(JournalEntry.run_id == run.id)):
            for line in entry.lines:
                add(line.account_code, line.account_name, line.debit - line.credit)

    return balances


def tie_out(db: Session, client_ref: str, period: FiscalPeriod | None) -> TieOut:
    """Compare a period's opening balances to the prior period's closing balances."""
    if period is None:
        return TieOut(checked=False, reason="No fiscal period is set for this work.")

    previous = prior_period(db, period)
    opening = latest(db, client_ref, period=period, kind=TrialBalanceKind.OPENING)

    if previous is None and opening is None:
        return TieOut(
            checked=False,
            reason=(
                "This is the earliest period held for this client and no opening trial "
                "balance was imported, so there is nothing to tie back to. Import one if "
                "the company traded before this period."
            ),
        )

    if previous is None:
        return TieOut(
            checked=False,
            reason=(
                "An opening trial balance was imported but no prior period exists in this "
                "system to check it against."
            ),
        )

    prior_closing = _closing_balances(db, client_ref, previous)
    if not prior_closing:
        previous_label = previous.label or "the prior period"
        return TieOut(
            checked=False,
            prior_label=previous.label,
            reason=(
                f"No trial balance or entries are held for {previous_label}, so this "
                "period's opening balances cannot be checked against it."
            ),
        )

    if opening is None:
        return TieOut(
            checked=False,
            prior_label=previous.label,
            reason=(
                f"No opening trial balance was imported for this period. The prior period "
                f"({previous.label}) has balances to check against — import the opening "
                "trial balance to have them compared."
            ),
        )

    chart = {account.code: account for account in chart_for(db, client_ref, active_only=False)}
    by_name = {normalise(account.name): account for account in chart.values()}

    opening_balances: dict[str, Decimal] = {}
    names: dict[str, str] = {}
    for line in opening.lines:
        account = chart.get(line.account_code) or by_name.get(normalise(line.account_name))
        if account is not None and account.closes_to_retained_earnings:
            continue
        code = account.code if account else line.account_code
        names[code] = account.name if account else line.account_name
        opening_balances[code] = opening_balances.get(code, ZERO) + line.net

    differences: list[TieOutLine] = []
    for code in sorted(set(opening_balances) | set(prior_closing)):
        here = opening_balances.get(code, ZERO)
        there = prior_closing.get(code, ZERO)
        if here != there:
            account = chart.get(code)
            differences.append(
                TieOutLine(
                    account_code=code,
                    account_name=account.name if account else names.get(code, ""),
                    opening=here,
                    prior_closing=there,
                )
            )

    total = sum((line.difference for line in differences), ZERO)
    return TieOut(
        checked=True,
        agrees=not differences,
        differences=differences,
        total_difference=total,
        prior_label=previous.label,
    )
