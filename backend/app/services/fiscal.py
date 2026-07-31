"""Creating, proposing and locking fiscal periods.

Two rules are enforced here rather than left to whoever is typing:

* **Periods may not overlap.** A transaction has to belong to exactly one year, or the
  question "what is this year's revenue" has more than one answer.
* **A period may not exceed 53 weeks** (s.249(1)). Longer is a typo, not an unusual year.

Locking is the other half. A filed year is closed, and the point of a lock is that it
stops the automated path too — an overnight run that posts into a year whose return went
to the CRA last month is exactly the failure this prevents.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.client import Client
from app.models.fiscal import (
    MAX_PERIOD_DAYS,
    FiscalPeriod,
    PeriodStatus,
    add_one_year,
    twelve_months_ending,
)
from app.models.user import User


class FiscalPeriodError(ValueError):
    """A period could not be created or changed as asked."""


def _overlapping(
    db: Session, client_ref: str, start: date, end: date, exclude_id: int | None = None
) -> FiscalPeriod | None:
    query = select(FiscalPeriod).where(
        FiscalPeriod.client_ref == client_ref,
        # Two ranges overlap when each starts before the other ends.
        FiscalPeriod.start_date <= end,
        FiscalPeriod.end_date >= start,
    )
    if exclude_id is not None:
        query = query.where(FiscalPeriod.id != exclude_id)
    return db.scalars(query).first()


def validate_range(
    db: Session, client_ref: str, start: date, end: date, exclude_id: int | None = None
) -> None:
    """Raise if this range cannot be a period for this client."""
    if end <= start:
        raise FiscalPeriodError("The period must end after it starts.")

    days = (end - start).days + 1
    if days > MAX_PERIOD_DAYS:
        raise FiscalPeriodError(
            f"A taxation year cannot exceed 53 weeks ({MAX_PERIOD_DAYS} days); "
            f"this one is {days} days. Check the dates."
        )

    clash = _overlapping(db, client_ref, start, end, exclude_id)
    if clash is not None:
        raise FiscalPeriodError(
            f"This overlaps the existing period {clash.start_date} to {clash.end_date}"
            f"{f' ({clash.label})' if clash.label else ''}. "
            "Periods cannot overlap — a transaction has to fall in exactly one year."
        )


def default_label(start: date, end: date) -> str:
    """`FY2025`, or `FY2025 (short year)` when it is not a full twelve months."""
    short = end < add_one_year(start) - timedelta(days=1)
    return f"FY{end.year}{' (short year)' if short else ''}"


def create_period(
    db: Session,
    client_ref: str,
    *,
    start_date: date,
    end_date: date,
    label: str = "",
    notes: str = "",
) -> FiscalPeriod:
    validate_range(db, client_ref, start_date, end_date)
    period = FiscalPeriod(
        client_ref=client_ref,
        start_date=start_date,
        end_date=end_date,
        label=label or default_label(start_date, end_date),
        notes=notes,
    )
    db.add(period)
    db.flush()
    return period


def latest_period(db: Session, client_ref: str) -> FiscalPeriod | None:
    return db.scalars(
        select(FiscalPeriod)
        .where(FiscalPeriod.client_ref == client_ref)
        .order_by(FiscalPeriod.end_date.desc())
    ).first()


def prior_period(db: Session, period: FiscalPeriod) -> FiscalPeriod | None:
    """The period immediately before this one, if there is one.

    "Immediately before" means the latest period ending on or before this one starts —
    not simply the previous row, because periods can be entered out of order.
    """
    return db.scalars(
        select(FiscalPeriod)
        .where(
            FiscalPeriod.client_ref == period.client_ref,
            FiscalPeriod.end_date < period.start_date,
        )
        .order_by(FiscalPeriod.end_date.desc())
    ).first()


def period_containing(db: Session, client_ref: str, when: date) -> FiscalPeriod | None:
    return db.scalars(
        select(FiscalPeriod).where(
            FiscalPeriod.client_ref == client_ref,
            FiscalPeriod.start_date <= when,
            FiscalPeriod.end_date >= when,
        )
    ).first()


def open_period(db: Session, client_ref: str) -> FiscalPeriod | None:
    """The latest period still open for posting."""
    return db.scalars(
        select(FiscalPeriod)
        .where(
            FiscalPeriod.client_ref == client_ref,
            FiscalPeriod.status == PeriodStatus.OPEN,
        )
        .order_by(FiscalPeriod.end_date.desc())
    ).first()


def propose_next(db: Session, client_ref: str) -> tuple[date, date] | None:
    """Suggest the next period's dates. Returns None when there is nothing to go on.

    The day after the last period ends, through the client's month-day year end. Where
    there is no history, the twelve months ending on the next occurrence of that month-day.
    The result is a *proposal* — a first year or a changed year end will not match it, and
    the person confirming is expected to change the dates when that is the case.
    """
    client = db.scalar(select(Client).where(Client.client_ref == client_ref))
    year_end = (client.fiscal_year_end if client else "") or ""

    previous = latest_period(db, client_ref)
    if previous is not None:
        start = previous.end_date + timedelta(days=1)
    elif year_end:
        # No history: assume a full year ending on the next year end.
        try:
            month, day = (int(part) for part in year_end.split("-"))
        except ValueError:
            return None
        today = date.today()
        end_year = today.year if (month, day) >= (today.month, today.day) else today.year + 1
        try:
            end = date(end_year, month, day)
        except ValueError:
            return None
        return twelve_months_ending(end), end
    else:
        return None

    if not year_end:
        return start, add_one_year(start) - timedelta(days=1)

    try:
        month, day = (int(part) for part in year_end.split("-"))
    except ValueError:
        return start, add_one_year(start) - timedelta(days=1)

    # The first occurrence of the month-day on or after the start date.
    for candidate_year in (start.year, start.year + 1):
        try:
            end = date(candidate_year, month, day)
        except ValueError:  # 29 Feb in a non-leap year
            continue
        if end >= start:
            return start, end
    return start, add_one_year(start) - timedelta(days=1)


def lock(db: Session, period: FiscalPeriod, *, actor: User | None, note: str = "") -> FiscalPeriod:
    period.status = PeriodStatus.LOCKED
    period.locked_at = datetime.now(UTC)
    period.locked_by_id = actor.id if actor else None
    period.lock_note = note
    db.flush()
    return period


def unlock(db: Session, period: FiscalPeriod, *, note: str = "") -> FiscalPeriod:
    """Reopen a period. Deliberately keeps `lock_note` and the audit trail.

    Reopening a filed year is a real decision with a reason behind it, and the record of
    it having been closed once is part of that story.
    """
    period.status = PeriodStatus.OPEN
    period.locked_at = None
    period.locked_by_id = None
    if note:
        period.lock_note = note
    db.flush()
    return period
