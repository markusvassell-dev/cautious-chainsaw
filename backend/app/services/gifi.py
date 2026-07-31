"""GIFI: the codes, and a trial balance grouped by them.

The General Index of Financial Information is how a T2 carries financial statements.
Schedule 100 is the balance sheet, Schedule 125 the income statement, and every account on
a client's chart has to map to a four-digit GIFI code before either can be filed. Doing it
by hand once per client is an hour; doing it every year because nothing remembered the
mapping is the reason this exists.

**The list below is a working subset, not the CRA's full index.** The complete index runs
to several hundred codes covering industries most owner-managed corporations never touch.
What is here is the set that covers a typical CCPC's chart, chosen so that the common case
needs no lookup — and any four-digit code can be entered by hand, so the subset is a
convenience rather than a constraint. Check an unusual mapping against the CRA's own index
rather than trusting this list to be complete.

Nothing here decides a mapping. Suggestions are matched on account name and offered; the
accountant sets the code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models.account import Account, AccountType
from app.models.run import BookkeepingRun
from app.services.accounts import chart_for, normalise
from app.services.trial_balance import WorkingTrialBalance, build_working

ZERO = Decimal("0.00")

#: Which schedule a code belongs on. 100 is the balance sheet, 125 the income statement.
BALANCE_SHEET = "100"
INCOME_STATEMENT = "125"


@dataclass(frozen=True)
class GifiCode:
    code: str
    label: str
    schedule: str
    #: Words in an account name that suggest this code. Matched as substrings.
    hints: tuple[str, ...] = ()


#: A working subset. See the module docstring — this is not the complete CRA index.
GIFI_CODES: tuple[GifiCode, ...] = (
    # --- Schedule 100: assets -----------------------------------------------
    GifiCode("1000", "Cash and deposits", BALANCE_SHEET, ("cash", "bank", "chequing", "savings")),
    GifiCode(
        "1060", "Accounts receivable", BALANCE_SHEET,
        ("accounts receivable", "trade receivable", "a/r"),
    ),
    GifiCode(
        "1120", "Allowance for doubtful accounts", BALANCE_SHEET,
        ("doubtful", "allowance for bad"),
    ),
    GifiCode(
        "1180", "Due from shareholders", BALANCE_SHEET,
        ("due from shareholder", "shareholder loan receivable"),
    ),
    GifiCode("1240", "Inventory", BALANCE_SHEET, ("inventory", "stock on hand")),
    GifiCode("1480", "Prepaid expenses", BALANCE_SHEET, ("prepaid",)),
    GifiCode("1600", "Land", BALANCE_SHEET, ("land",)),
    GifiCode("1680", "Buildings", BALANCE_SHEET, ("building",)),
    GifiCode("1740", "Machinery and equipment", BALANCE_SHEET, ("machinery", "equipment")),
    GifiCode("1742", "Motor vehicles", BALANCE_SHEET, ("vehicle", "automobile", "truck", "car")),
    GifiCode("1774", "Computer equipment", BALANCE_SHEET, ("computer", "hardware", "laptop")),
    GifiCode("1780", "Furniture and fixtures", BALANCE_SHEET, ("furniture", "fixture")),
    GifiCode(
        "1900", "Accumulated amortization", BALANCE_SHEET,
        ("accumulated amortization", "accumulated depreciation"),
    ),
    # --- Schedule 100: liabilities and equity -------------------------------
    GifiCode(
        "2600", "Accounts payable", BALANCE_SHEET,
        ("accounts payable", "trade payable", "a/p"),
    ),
    GifiCode("2620", "Accrued liabilities", BALANCE_SHEET, ("accrued", "accrual")),
    GifiCode(
        "2680", "Taxes payable", BALANCE_SHEET,
        ("income tax payable", "taxes payable", "corporate tax payable"),
    ),
    GifiCode("2700", "GST/HST payable", BALANCE_SHEET, ("hst", "gst", "sales tax payable")),
    GifiCode(
        "2780", "Due to shareholders", BALANCE_SHEET,
        ("due to shareholder", "shareholder loan", "shareholder advance"),
    ),
    GifiCode(
        "2860", "Long-term debt", BALANCE_SHEET,
        ("long term", "long-term", "mortgage", "term loan"),
    ),
    GifiCode(
        "3500", "Common shares", BALANCE_SHEET,
        ("common share", "share capital", "capital stock"),
    ),
    GifiCode("3600", "Retained earnings", BALANCE_SHEET, ("retained earnings", "deficit")),
    GifiCode("3700", "Dividends declared", BALANCE_SHEET, ("dividend",)),
    # --- Schedule 125: revenue ----------------------------------------------
    GifiCode(
        "8000", "Trade sales of goods and services", INCOME_STATEMENT,
        ("sales", "revenue", "fees earned", "consulting"),
    ),
    GifiCode("8090", "Interest income", INCOME_STATEMENT, ("interest income", "interest earned")),
    GifiCode(
        "8210", "Realised gains on disposal of assets", INCOME_STATEMENT,
        ("gain on disposal", "gain on sale"),
    ),
    # --- Schedule 125: cost of sales and expenses ---------------------------
    GifiCode(
        "8320", "Purchases and materials", INCOME_STATEMENT,
        ("purchase", "materials", "cost of goods", "cogs"),
    ),
    GifiCode("8360", "Subcontracts", INCOME_STATEMENT, ("subcontract",)),
    GifiCode(
        "8500", "Advertising and promotion", INCOME_STATEMENT,
        ("advertising", "promotion", "marketing"),
    ),
    GifiCode("8520", "Meals and entertainment", INCOME_STATEMENT, ("meals", "entertainment")),
    GifiCode("8620", "Insurance", INCOME_STATEMENT, ("insurance",)),
    GifiCode(
        "8710", "Interest and bank charges", INCOME_STATEMENT,
        ("bank charge", "bank fee", "interest expense", "interest"),
    ),
    GifiCode(
        "8760", "Business taxes, licences and memberships", INCOME_STATEMENT,
        ("licence", "license", "membership", "dues", "business tax"),
    ),
    GifiCode("8810", "Office expenses", INCOME_STATEMENT, ("office", "stationery", "supplies")),
    GifiCode(
        "8860", "Professional fees", INCOME_STATEMENT,
        ("professional fee", "legal", "accounting fee", "audit"),
    ),
    GifiCode(
        "8871", "Management and administration fees", INCOME_STATEMENT,
        ("management fee", "administration fee"),
    ),
    GifiCode("8910", "Rent", INCOME_STATEMENT, ("rent", "lease")),
    GifiCode("8960", "Repairs and maintenance", INCOME_STATEMENT, ("repair", "maintenance")),
    GifiCode("9060", "Salaries and wages", INCOME_STATEMENT, ("salar", "wage", "payroll")),
    GifiCode("9130", "Supplies", INCOME_STATEMENT, ("supplies",)),
    GifiCode("9180", "Property taxes", INCOME_STATEMENT, ("property tax",)),
    GifiCode("9200", "Travel expenses", INCOME_STATEMENT, ("travel", "mileage", "airfare")),
    GifiCode(
        "9220", "Utilities", INCOME_STATEMENT,
        ("utilit", "hydro", "electric", "gas bill", "water"),
    ),
    GifiCode(
        "9225", "Telephone and communications", INCOME_STATEMENT,
        ("telephone", "phone", "internet", "communication"),
    ),
    GifiCode(
        "9270", "Other expenses", INCOME_STATEMENT,
        ("other expense", "miscellaneous", "sundry"),
    ),
    GifiCode(
        "9280", "Amortization of tangible assets", INCOME_STATEMENT,
        ("amortization", "depreciation"),
    ),
)

BY_CODE: dict[str, GifiCode] = {entry.code: entry for entry in GIFI_CODES}

_FOUR_DIGITS = re.compile(r"^\d{4}$")


def is_valid_code(code: str) -> bool:
    """Any four digits. Deliberately not "is in our list".

    The subset above is a convenience; refusing a code because this file has not heard of
    it would make the tool less capable than a piece of paper.
    """
    return bool(_FOUR_DIGITS.match((code or "").strip()))


def suggest(account: Account) -> GifiCode | None:
    """The most likely GIFI code for an account, or None when nothing fits.

    Longest hint wins, so "interest income" beats "interest" and a specific match is not
    lost to a generic one. Suggestions are only ever offered — never applied.
    """
    name = normalise(account.name)
    if not name:
        return None

    best: tuple[int, GifiCode] | None = None
    for entry in GIFI_CODES:
        # A code from the wrong schedule is never right, whatever the words say.
        wants_balance_sheet = account.type in (
            AccountType.ASSET,
            AccountType.LIABILITY,
            AccountType.EQUITY,
        )
        if wants_balance_sheet != (entry.schedule == BALANCE_SHEET):
            continue
        for hint in entry.hints:
            if hint in name and (best is None or len(hint) > best[0]):
                best = (len(hint), entry)
    return best[1] if best else None


@dataclass
class GifiGroup:
    code: str
    label: str
    schedule: str
    debit: Decimal = ZERO
    credit: Decimal = ZERO
    accounts: list[str] = field(default_factory=list)

    @property
    def net(self) -> Decimal:
        return self.debit - self.credit


@dataclass
class GifiTrialBalance:
    """A trial balance grouped by GIFI code — what a tax package imports."""

    groups: list[GifiGroup] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)
    working: WorkingTrialBalance | None = None

    @property
    def total_debit(self) -> Decimal:
        return sum((group.debit for group in self.groups), ZERO)

    @property
    def total_credit(self) -> Decimal:
        return sum((group.credit for group in self.groups), ZERO)

    @property
    def balances(self) -> bool:
        return self.total_debit == self.total_credit

    @property
    def is_complete(self) -> bool:
        return not self.unmapped


def coverage(db: Session, client_ref: str) -> tuple[int, list[Account]]:
    """How much of a chart carries a GIFI code, and which accounts do not."""
    chart = chart_for(db, client_ref)
    missing = [account for account in chart if not account.gifi_code]
    return len(chart), missing


def build(db: Session, run: BookkeepingRun, *, approved_only: bool = True) -> GifiTrialBalance:
    """Group a run's adjusted trial balance by GIFI code.

    Unmapped accounts are listed rather than dropped or lumped into a catch-all: a total
    that silently excludes three accounts is worse than one that says which three.
    """
    working = build_working(db, run, approved_only=approved_only)
    chart = {account.code: account for account in chart_for(db, run.client_ref, active_only=False)}

    groups: dict[str, GifiGroup] = {}
    unmapped: list[str] = []

    for line in working.lines:
        account = chart.get(line.account_code)
        code = account.gifi_code if account else ""
        if not code:
            label = " ".join(part for part in (line.account_code, line.account_name) if part)
            if label and (line.adjusted_debit or line.adjusted_credit):
                unmapped.append(label)
            continue

        known = BY_CODE.get(code)
        group = groups.setdefault(
            code,
            GifiGroup(
                code=code,
                label=known.label if known else "",
                schedule=known.schedule if known else "",
            ),
        )
        group.debit += line.adjusted_debit
        group.credit += line.adjusted_credit
        group.accounts.append(line.account_name or line.account_code)

    ordered = sorted(groups.values(), key=lambda group: group.code)
    return GifiTrialBalance(groups=ordered, unmapped=sorted(set(unmapped)), working=working)
