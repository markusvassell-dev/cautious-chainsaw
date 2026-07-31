"""Trial balances.

A year-end working paper has a shape every accountant recognises:

    Account | Per client (unadjusted) | Adjustments Dr/Cr | Adjusted

The left column is what the client's own books say. The middle is the adjusting entries
this system prepared. The right is what the financial statements and the T2 are built
from. Without the left column there is nothing to adjust *to* — journal entries floating
free of a trial balance cannot be reconciled to anything, and "does this agree to the
client's books?" has no answer.

Two kinds are stored, and they answer different questions:

* **`client`** — the unadjusted balances at the period end, as exported from QuickBooks,
  Sage or wherever the client keeps their books.
* **`opening`** — the balances at the *start* of the period. Only needed when the prior
  year is not in this system; where it is, the prior period's adjusted balances are the
  opening balances, and deriving them beats retyping them.

The adjusted column is never stored. It is unadjusted plus the entries, recomputed every
time it is asked for, for the same reason journal entry balance is not stored: a figure
that is saved is a figure that can silently disagree with what it was derived from.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class TrialBalanceKind(str, enum.Enum):
    CLIENT = "client"
    OPENING = "opening"


class TrialBalance(Base):
    """One set of balances, for one client, at one point in time."""

    __tablename__ = "trial_balances"
    __table_args__ = (Index("ix_trial_balances_client_period", "client_ref", "period_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    client_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    period_id: Mapped[int | None] = mapped_column(
        ForeignKey("fiscal_periods.id", ondelete="CASCADE"), index=True, nullable=True
    )

    kind: Mapped[TrialBalanceKind] = mapped_column(
        Enum(TrialBalanceKind, native_enum=False, length=20),
        default=TrialBalanceKind.CLIENT,
        nullable=False,
    )
    label: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    source_filename: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)

    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    imported_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    lines: Mapped[list[TrialBalanceLine]] = relationship(
        back_populates="trial_balance",
        cascade="all, delete-orphan",
        order_by="TrialBalanceLine.account_code",
    )
    imported_by: Mapped[User | None] = relationship(foreign_keys=[imported_by_id])

    @property
    def total_debit(self) -> Decimal:
        return sum((line.debit for line in self.lines), Decimal("0"))

    @property
    def total_credit(self) -> Decimal:
        return sum((line.credit for line in self.lines), Decimal("0"))

    @property
    def balances(self) -> bool:
        """Whether the trial balance actually balances.

        A trial balance that does not is not a trial balance. Recomputed rather than
        stored, so it cannot disagree with its own lines.
        """
        return self.total_debit == self.total_credit

    @property
    def out_by(self) -> Decimal:
        return self.total_debit - self.total_credit

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<TrialBalance {self.client_ref} {self.kind.value} {len(self.lines)} lines>"


class TrialBalanceLine(Base):
    """One account's balance.

    Debit and credit are separate columns rather than one signed number because that is
    how a trial balance is read, written and checked. Collapsing them to a signed figure
    would mean deciding a sign convention at import and un-deciding it at every display.
    """

    __tablename__ = "trial_balance_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    trial_balance_id: Mapped[int] = mapped_column(
        ForeignKey("trial_balances.id", ondelete="CASCADE"), index=True, nullable=False
    )

    account_code: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    account_name: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    debit: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)
    credit: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)

    trial_balance: Mapped[TrialBalance] = relationship(back_populates="lines")

    @property
    def net(self) -> Decimal:
        """Debit-positive. One number, for arithmetic that does not care about columns."""
        return self.debit - self.credit
