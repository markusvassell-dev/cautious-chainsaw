"""The chart of accounts.

Until this table existed, the engine invented account names from whatever it had seen in
last year's files. That produces work that looks right and reconciles to nothing: "Bank
charges", "Bank Charges" and "Bank fees" are three accounts to a computer and one to an
accountant, and none of them necessarily matches what is actually in the client's
QuickBooks or Sage file.

A chart of accounts turns account selection from generation into **classification**. The
engine is given the client's real accounts and has to choose one, which means a wrong
answer is a wrong choice among known options — reviewable, correctable, and learnable as a
rule — rather than a plausible new string nobody can trace.

Two tax fields hang off each account. `gifi_code` is what a T2 actually files financial
statements as — schedules 100 and 125 are the chart, restated by GIFI code. `tax_role`
identifies the handful of accounts whose *identity* matters rather than their name: the
shareholder loan, the HST accounts, amortization. Tagging one turns on the check that
depends on it, so an untagged chart gets fewer suggestions rather than wrong ones.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import DateTime, Enum, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.tax import TaxRole


def utcnow() -> datetime:
    return datetime.now(UTC)


class AccountType(str, enum.Enum):
    """The five statement categories.

    Deliberately not a free-text field: the type decides which side of the trial balance
    an account belongs on and whether it closes to retained earnings at year end, so it
    has to be one of a known set for any of that arithmetic to be possible.
    """

    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    REVENUE = "revenue"
    EXPENSE = "expense"


#: Which side increases the account. Assets and expenses are debit-normal; everything
#: else is credit-normal. Used to present a trial balance in the columns an accountant
#: expects rather than as signed numbers.
DEBIT_NORMAL = frozenset({AccountType.ASSET, AccountType.EXPENSE})

#: Revenue and expense accounts close to retained earnings at year end; balance sheet
#: accounts carry forward. This is what makes an opening-balance tie-out checkable.
CLOSES_TO_RETAINED_EARNINGS = frozenset({AccountType.REVENUE, AccountType.EXPENSE})


class Account(Base):
    """One account on one client's chart."""

    __tablename__ = "accounts"
    __table_args__ = (
        # A code identifies an account within a client's chart, and nothing stops two
        # clients using 6100 for different things.
        UniqueConstraint("client_ref", "code", name="uq_accounts_client_code"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)

    code: Mapped[str] = mapped_column(String(60), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    type: Mapped[AccountType] = mapped_column(
        Enum(AccountType, native_enum=False, length=20), nullable=False
    )

    #: T2 schedules 100 and 125. Any four digits; see `app/services/gifi.py`.
    gifi_code: Mapped[str] = mapped_column(String(10), default="", nullable=False)

    #: What this account is for tax purposes, where that is not obvious from its name.
    #: Tagging turns on the checks that depend on it — the s.15(2) shareholder-loan watch,
    #: the HST reconciliation, the Schedule 1 add-back proposals — so an untagged chart
    #: simply gets fewer suggestions rather than wrong ones.
    tax_role: Mapped[TaxRole] = mapped_column(
        Enum(TaxRole, native_enum=False, length=30),
        default=TaxRole.NONE,
        nullable=False,
    )

    #: An account that is no longer used but must keep existing, because prior-year
    #: figures and old entries still reference it. Deleting it would orphan history.
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)

    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    @property
    def is_debit_normal(self) -> bool:
        return self.type in DEBIT_NORMAL

    @property
    def closes_to_retained_earnings(self) -> bool:
        return self.type in CLOSES_TO_RETAINED_EARNINGS

    @property
    def label(self) -> str:
        """`6100 Bank charges` — how an accountant refers to it out loud."""
        return f"{self.code} {self.name}".strip()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Account {self.client_ref} {self.code} {self.name!r}>"
