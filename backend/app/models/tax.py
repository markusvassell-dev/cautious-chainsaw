"""The T2 layer: CCA pools, the Schedule 1 worksheet, HST returns and tax rates.

**What this module does and does not do.** The spec's first safeguard says the system must
not reach tax conclusions, and nothing here does. Every model below either records what a
person entered, or performs arithmetic on figures a person confirmed. The division is
deliberate and runs through the whole module:

* **Mechanical** — a UCC continuity, a GIFI-grouped trial balance, HST filed against HST
  per books. These are arithmetic on known figures. Getting them wrong is a mistake, not a
  judgement, so the system does them.
* **Judgement** — whether a meal is 50% deductible, whether a shareholder loan falls within
  the s.15(2) window, what CCA to claim this year. These have filing consequences. The
  system lays out the worksheet, proposes candidate figures from the trial balance, adds
  the column up, and *waits for a person*. Nothing is treated as confirmed until somebody
  confirms it, and a worksheet that has not been confirmed says so.

The `is_confirmed` flag on a Schedule 1 line is the load-bearing part of that. A proposed
amount is a suggestion with an account reference attached; a confirmed one is the
accountant's figure. They are never rendered as the same thing.
"""

from __future__ import annotations

import enum
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User

ZERO = Decimal("0.00")


def utcnow() -> datetime:
    return datetime.now(UTC)


class TaxRole(str, enum.Enum):
    """What an account is, for tax purposes, when that is not obvious from its name.

    Only the roles this system actually acts on. Tagging an account as a shareholder loan
    turns on the s.15(2) watch; tagging the HST accounts makes the return reconcilable.
    Everything else stays untagged, because a role nothing reads is a field that rots.
    """

    NONE = "none"
    SHAREHOLDER_LOAN = "shareholder_loan"
    HST_COLLECTED = "hst_collected"
    HST_INPUT_TAX_CREDIT = "hst_input_tax_credit"
    AMORTIZATION = "amortization"
    MEALS_AND_ENTERTAINMENT = "meals_and_entertainment"
    NON_DEDUCTIBLE = "non_deductible"


class CcaPool(Base):
    """One CCA class for one client for one period — a row of Schedule 8.

    The claim is stored separately from the maximum because claiming less than the maximum
    is an ordinary, deliberate decision: a corporation with a loss usually claims nil to
    preserve the UCC. A system that always claimed the maximum would quietly make that
    decision for the accountant every year.
    """

    __tablename__ = "cca_pools"
    __table_args__ = (
        UniqueConstraint("client_ref", "period_id", "class_code", name="uq_cca_pool"),
        Index("ix_cca_pools_client_period", "client_ref", "period_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    period_id: Mapped[int | None] = mapped_column(
        ForeignKey("fiscal_periods.id", ondelete="CASCADE"), index=True, nullable=True
    )

    #: "8", "10.1", "50" — a string because 10.1 is a class, not a number.
    class_code: Mapped[str] = mapped_column(String(10), nullable=False)
    description: Mapped[str] = mapped_column(String(300), default="", nullable=False)

    opening_ucc: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)
    additions: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)
    disposals: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)

    #: The declining-balance rate, as a percentage. Editable per pool because a class's
    #: rate is a fact about the class, and the classes change.
    rate_percent: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=0, nullable=False)

    #: What net additions are multiplied by in the year of acquisition. 0.5 is the
    #: half-year rule; the Accelerated Investment Incentive replaces it with an enhanced
    #: factor that is being phased out. Stored per pool rather than derived, because the
    #: phase-out schedule is legislation that changes and this system must not be the
    #: thing that is out of date. See `app/services/cca.py`.
    first_year_factor: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), default=Decimal("0.5"), nullable=False
    )

    #: What the accountant is actually claiming. Null means "claim the maximum".
    claim_override: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)

    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    # --- The continuity, recomputed rather than stored ---------------------

    @property
    def net_additions(self) -> Decimal:
        """Additions less disposals, floored at nil.

        Where disposals exceed additions there is no first-year adjustment to make; the
        excess simply reduces the pool.
        """
        net = self.additions - self.disposals
        return net if net > ZERO else ZERO

    @property
    def first_year_adjustment(self) -> Decimal:
        """The reduction (or enhancement) applied to net additions in the year acquired."""
        return (self.net_additions * (self.first_year_factor - Decimal("1"))).quantize(
            Decimal("0.01")
        )

    @property
    def ucc_before_cca(self) -> Decimal:
        base = self.opening_ucc + self.additions - self.disposals
        return base if base > ZERO else ZERO

    @property
    def cca_base(self) -> Decimal:
        """The amount the rate is applied to, after the first-year adjustment."""
        base = self.ucc_before_cca + self.first_year_adjustment
        return base if base > ZERO else ZERO

    @property
    def maximum_cca(self) -> Decimal:
        return (self.cca_base * self.rate_percent / Decimal("100")).quantize(Decimal("0.01"))

    @property
    def cca_claimed(self) -> Decimal:
        """What is being claimed: the override where set, otherwise the maximum.

        Capped at the maximum. A claim above it is not a decision, it is an error, and
        silently allowing it would produce a Schedule 8 that does not foot.
        """
        if self.claim_override is None:
            return self.maximum_cca
        capped = min(self.claim_override, self.maximum_cca)
        return capped if capped > ZERO else ZERO

    @property
    def closing_ucc(self) -> Decimal:
        return self.ucc_before_cca - self.cca_claimed

    @property
    def is_negative(self) -> bool:
        """Whether disposals exceeded the pool — recapture territory.

        Reported, never concluded: whether this is recapture, a terminal loss, or neither
        depends on facts this system does not hold.
        """
        return self.opening_ucc + self.additions - self.disposals < ZERO

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<CcaPool {self.client_ref} class {self.class_code}>"


class ScheduleOneItem(Base):
    """One line of the accounting-income-to-taxable-income reconciliation.

    Every line is either an addition or a deduction, and every line has to be confirmed by
    a person before it counts as anything but a suggestion.
    """

    __tablename__ = "schedule_one_items"
    __table_args__ = (Index("ix_schedule_one_run_key", "run_id", "line_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("bookkeeping_runs.id", ondelete="CASCADE"), index=True, nullable=False
    )

    #: Stable identifier for the standard line, so a re-proposal updates rather than
    #: duplicating. Custom lines carry a generated key.
    line_key: Mapped[str] = mapped_column(String(60), nullable=False)
    label: Mapped[str] = mapped_column(String(300), nullable=False)
    #: True adds to accounting income, False deducts from it.
    is_addition: Mapped[bool] = mapped_column(default=True, nullable=False)

    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)
    #: Where the figure came from, in words a person can check. Kept in step with
    #: `amount`: a line confirmed at something other than the proposal says so, rather
    #: than leaving arithmetic on the page that no longer supports the number beside it.
    basis: Mapped[str] = mapped_column(String(400), default="", nullable=False)

    #: What the system proposed, kept even after somebody confirms a different figure.
    #: Null on a line that was never proposed — a custom line entered by hand. This is
    #: what makes an override visible: "the accountant took a different view here" is a
    #: fact a reviewer needs, and it is lost if confirming just overwrites the number.
    proposed_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)

    #: Until this is true the amount is a suggestion, not the accountant's figure.
    is_confirmed: Mapped[bool] = mapped_column(default=False, nullable=False)
    confirmed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    confirmed_by: Mapped[User | None] = relationship(foreign_keys=[confirmed_by_id])

    @property
    def signed_amount(self) -> Decimal:
        return self.amount if self.is_addition else -self.amount

    @property
    def is_overridden(self) -> bool:
        """Whether a person confirmed a figure other than the one proposed."""
        return (
            self.is_confirmed
            and self.proposed_amount is not None
            and self.amount != self.proposed_amount
        )


class HstReturn(Base):
    """What was filed, so it can be compared with what the books say.

    The system does not compute an HST liability; it holds the figures from the returns
    the client actually filed and subtracts them from the balances in the ledger. A
    difference is a fact worth knowing at year end, and the explanation is the
    accountant's.
    """

    __tablename__ = "hst_returns"
    __table_args__ = (
        Index("ix_hst_returns_client_period", "client_ref", "period_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    period_id: Mapped[int | None] = mapped_column(
        ForeignKey("fiscal_periods.id", ondelete="CASCADE"), index=True, nullable=True
    )

    label: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)

    collected_filed: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)
    itc_filed: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    @property
    def net_filed(self) -> Decimal:
        return self.collected_filed - self.itc_filed


class TaxRate(Base):
    """Corporate tax rates, maintained by the firm.

    Reference data, deliberately not a calculation. These change most years and vary by
    province, and a rate hardcoded in an application is a rate that is wrong the moment
    a budget passes. Nothing in this system computes a tax provision from them; they are
    here so the accountant doing that work has the firm's own agreed figures in front of
    them rather than a search engine.
    """

    __tablename__ = "tax_rates"
    __table_args__ = (
        UniqueConstraint("jurisdiction", "tax_year", "kind", name="uq_tax_rate"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    #: "federal", or a province code such as "ON", "BC", "AB".
    jurisdiction: Mapped[str] = mapped_column(String(20), nullable=False)
    tax_year: Mapped[int] = mapped_column(Integer, nullable=False)
    #: "general" or "small_business".
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    rate_percent: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    updated_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    updated_by: Mapped[User | None] = relationship(foreign_keys=[updated_by_id])

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<TaxRate {self.jurisdiction} {self.tax_year} {self.kind} {self.rate_percent}%>"
