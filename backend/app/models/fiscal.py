"""Fiscal periods.

The client record carries a fiscal year *end* as `MM-DD`, which is enough to say "this
client has a September year end" and not nearly enough to do a year-end with. A period of
account needs real dates, because three ordinary situations break the month-day assumption:

* **A first year.** A corporation incorporated in March with a December year end has a
  nine-month first taxation year, not a twelve-month one.
* **A changed year end.** Amalgamation, wind-up, or an acquisition of control under
  s.249(4) all deem a year end mid-stream, and the stub period that follows is a real
  taxation year with its own return.
* **A final year.** The period ends when the corporation does.

So a period is stored, not derived. `MM-DD` on the client becomes what it should have been
all along: the default used to *propose* the next period, which a person then confirms.

A period also owns the answer to "may anything still be posted here". Once a return has
been filed, the year is closed and nothing — no person and certainly no automated run —
posts into it again without an explicit, audited unlock.
"""

from __future__ import annotations

import enum
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Date, DateTime, Enum, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User

# The Income Tax Act caps a taxation year at 53 weeks (s.249(1)). A period longer than
# that is a data-entry error, not an unusual year.
MAX_PERIOD_DAYS = 371


def utcnow() -> datetime:
    return datetime.now(UTC)


def add_one_year(start: date) -> date:
    """The same day next year, tolerating 29 February."""
    try:
        return start.replace(year=start.year + 1)
    except ValueError:
        # 29 Feb in a non-leap year. 28 Feb is the conventional answer.
        return start.replace(year=start.year + 1, day=28)


def subtract_one_year(start: date) -> date:
    """The same day last year, tolerating 29 February."""
    try:
        return start.replace(year=start.year - 1)
    except ValueError:
        return start.replace(year=start.year - 1, day=28)


def twelve_months_ending(end: date) -> date:
    """The start date of a full twelve-month period ending on `end`.

    A year ending 31 December 2025 starts 1 January 2025 — the day after the same date a
    year earlier, not that date itself, because both ends are inclusive.
    """
    return subtract_one_year(end) + timedelta(days=1)


class PeriodStatus(str, enum.Enum):
    OPEN = "open"
    LOCKED = "locked"


class FiscalPeriod(Base):
    """One period of account for one client."""

    __tablename__ = "fiscal_periods"
    __table_args__ = (
        Index("ix_fiscal_periods_client_start", "client_ref", "start_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)

    # Free text so a firm can call it whatever it calls it — "FY2025", "2025 stub".
    label: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)

    status: Mapped[PeriodStatus] = mapped_column(
        Enum(PeriodStatus, native_enum=False, length=20),
        default=PeriodStatus.OPEN,
        nullable=False,
    )
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    lock_note: Mapped[str] = mapped_column(Text, default="", nullable=False)

    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    locked_by: Mapped[User | None] = relationship(foreign_keys=[locked_by_id])

    # --- Derived facts -----------------------------------------------------

    @property
    def days(self) -> int:
        """Length of the period, counting both end days."""
        return (self.end_date - self.start_date).days + 1

    @property
    def is_short_year(self) -> bool:
        """Whether this period is materially shorter than twelve months.

        Worth surfacing rather than leaving for someone to notice: a short year prorates
        the CCA claim and the small business deduction, so an accountant treating a
        nine-month stub as a full year overstates both.
        """
        return self.end_date < add_one_year(self.start_date) - timedelta(days=1)

    @property
    def is_locked(self) -> bool:
        return self.status is PeriodStatus.LOCKED

    def contains(self, when: date) -> bool:
        return self.start_date <= when <= self.end_date

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<FiscalPeriod {self.client_ref} {self.start_date}..{self.end_date}>"
