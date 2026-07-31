"""Correcting a prepared journal entry.

Before this existed a reviewer had two options: approve the entry, or reject it. That is
not how a year-end works. The model books $1,240 to Bank charges; $890 of it is bank
charges and $350 is interest. The accountant wants to split the line, not throw away a
correct date, memo, citation and the other three lines with it.

Three things make an edit safe to allow:

* **The model's original proposal is snapshotted**, once, on the first edit. The file can
  always answer "what did the AI actually say before anyone touched it?", which is the
  question that matters if the work is ever reviewed. Later edits do not overwrite it —
  the first snapshot is the machine's answer, and there is only ever one of those.
* **A locked period refuses the edit.** A filed year does not change because somebody had
  the entry open in another tab.
* **The entry returns to pending.** Correcting an entry somebody already approved
  invalidates that approval; leaving it approved would mean the sign-off referred to
  figures that are no longer there.

Balance is not stored and so cannot drift: `balances` recomputes from the lines every
time it is read. An edit that leaves the entry unbalanced is *allowed* and flagged, for
the same reason the engine keeps unbalanced model output — an accountant part-way through
a correction should not have their work refused, they should be told it does not balance
yet.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.account import Account
from app.models.fiscal import FiscalPeriod
from app.models.run import (
    BookkeepingRun,
    DecisionOrigin,
    JournalEntry,
    JournalLine,
    ReviewStatus,
)
from app.models.user import User
from app.services.accounts import chart_for, resolve
from app.services.fiscal import period_containing


class EntryEditError(ValueError):
    """The entry cannot be changed as asked."""


@dataclass
class LineInput:
    account_code: str = ""
    account_name: str = ""
    debit: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")
    description: str = ""


@dataclass
class EditOutcome:
    entry: JournalEntry
    warnings: list[str] = field(default_factory=list)


def _money(value: object, label: str) -> Decimal:
    if value in (None, ""):
        return Decimal("0")
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as exc:
        raise EntryEditError(f"{label} is not an amount: {value!r}") from exc
    if amount < 0:
        raise EntryEditError(
            f"{label} cannot be negative. Put the amount on the other side instead — "
            "a negative debit is a credit, and writing it as one keeps the entry readable."
        )
    return amount


def snapshot(entry: JournalEntry) -> dict:
    """What the entry looks like right now, as plain data."""
    return {
        "entry_date": entry.entry_date,
        "memo": entry.memo,
        "confidence": str(entry.confidence),
        "source_document_name": entry.source_document_name,
        "lines": [
            {
                "account_code": line.account_code,
                "account_name": line.account_name,
                "debit": str(line.debit),
                "credit": str(line.credit),
                "description": line.description,
            }
            for line in entry.lines
        ],
    }


def _parse_entry_date(value: str) -> date | None:
    try:
        return date.fromisoformat((value or "").strip()[:10])
    except ValueError:
        return None


def check_period(db: Session, run: BookkeepingRun, entry_date: str) -> tuple[str, bool]:
    """Return (warning, blocked) for an entry date against the client's periods.

    Blocked means a locked period: the edit must be refused. A warning covers the softer
    problems — a date outside every period, or no periods defined yet — which are worth
    saying out loud but are not reasons to stop somebody working.
    """
    parsed = _parse_entry_date(entry_date)
    if parsed is None:
        return (f"{entry_date!r} is not a readable date (expected YYYY-MM-DD).", False)

    period = period_containing(db, run.client_ref, parsed)
    if period is None:
        any_period = db.scalars(
            select(FiscalPeriod).where(FiscalPeriod.client_ref == run.client_ref).limit(1)
        ).first()
        if any_period is None:
            return ("", False)  # No periods configured; nothing to check against.
        return (
            f"{parsed.isoformat()} does not fall in any fiscal period defined for this "
            "client. Check the date, or add the period.",
            False,
        )
    if period.is_locked:
        return (
            f"{parsed.isoformat()} falls in {period.label or 'a period'} "
            f"({period.start_date} to {period.end_date}), which is locked. "
            "Unlock the period if this genuinely needs to change.",
            True,
        )
    return ("", False)


def check_accounts(db: Session, client_ref: str, lines: list[LineInput]) -> list[str]:
    """Warn about any line posting somewhere that is not on the client's chart.

    A warning rather than a refusal: a chart may be mid-import, and an accountant who
    knows the account exists should not be blocked by this system's copy of the chart
    being a day out of date.
    """
    chart = chart_for(db, client_ref)
    if not chart:
        return []

    unknown: list[str] = []
    for line in lines:
        if not (line.account_code or line.account_name):
            continue
        if resolve(chart, line.account_code, line.account_name) is None:
            label = " ".join(part for part in (line.account_code, line.account_name) if part)
            unknown.append(label)

    if not unknown:
        return []
    return [
        f"Not on this client's chart of accounts: {', '.join(sorted(set(unknown)))}. "
        "Add the account, or post to an existing one."
    ]


def edit_entry(
    db: Session,
    entry: JournalEntry,
    *,
    actor: User | None,
    entry_date: str | None = None,
    memo: str | None = None,
    lines: list[LineInput] | None = None,
    note: str = "",
) -> EditOutcome:
    """Apply a person's correction to a prepared entry."""
    run = db.get(BookkeepingRun, entry.run_id)
    if run is None:  # pragma: no cover - a run always exists for an entry
        raise EntryEditError("This entry's run no longer exists.")

    proposed_date = entry_date if entry_date is not None else entry.entry_date
    period_warning, blocked = check_period(db, run, proposed_date)
    if blocked:
        raise EntryEditError(period_warning)

    warnings = [period_warning] if period_warning else []

    if lines is not None:
        if not lines:
            raise EntryEditError(
                "An entry needs at least one line. To remove the entry entirely, reject it."
            )
        for index, line in enumerate(lines, start=1):
            line.debit = _money(line.debit, f"Line {index} debit")
            line.credit = _money(line.credit, f"Line {index} credit")
            if line.debit and line.credit:
                raise EntryEditError(
                    f"Line {index} has both a debit and a credit. Split it into two lines."
                )
            if not line.debit and not line.credit:
                raise EntryEditError(f"Line {index} has no amount.")
            if not (line.account_code or line.account_name):
                raise EntryEditError(f"Line {index} has no account.")
        warnings += check_accounts(db, run.client_ref, lines)

    # Snapshot before the first change, never after — this is the model's answer, and
    # overwriting it on a second edit would lose it for good.
    if entry.original_proposal is None:
        entry.original_proposal = snapshot(entry)

    if entry_date is not None:
        entry.entry_date = entry_date
    if memo is not None:
        entry.memo = memo

    if lines is not None:
        chart = chart_for(db, run.client_ref)
        entry.lines.clear()
        db.flush()  # emit the deletes before inserting, so ordering stays predictable
        for line in lines:
            match = resolve(chart, line.account_code, line.account_name) if chart else None
            entry.lines.append(
                JournalLine(
                    # Where the account is known, its code and name are taken from the
                    # chart rather than from what was typed. Two spellings of one account
                    # is the problem the chart exists to solve.
                    account_code=match.code if match else line.account_code,
                    account_name=match.name if match else line.account_name,
                    debit=line.debit,
                    credit=line.credit,
                    description=line.description,
                )
            )

    entry.edited_at = datetime.now(UTC)
    entry.edited_by_id = actor.id if actor else None
    entry.edit_note = note

    # A correction invalidates any earlier sign-off: the approval was of different figures.
    if entry.review_status is not ReviewStatus.PENDING:
        entry.review_status = ReviewStatus.PENDING
        entry.reviewed_by_id = None
        entry.reviewed_at = None
        entry.review_note = ""
        warnings.append(
            "This entry had already been reviewed. The correction returned it to pending, "
            "because the earlier decision was about different figures."
        )

    # The decisions that produced this entry are no longer purely the model's.
    if entry.source_document_id:
        from app.models.run import AIDecision

        for decision in db.scalars(
            select(AIDecision).where(
                AIDecision.run_id == entry.run_id,
                AIDecision.source_document_id == entry.source_document_id,
                AIDecision.origin == DecisionOrigin.AUTOMATIC,
            )
        ):
            decision.origin = DecisionOrigin.HUMAN_CORRECTED
            decision.reviewed_by_id = actor.id if actor else None
            decision.reviewed_at = datetime.now(UTC)

    db.flush()

    if not entry.balances:
        warnings.append(
            f"The entry does not balance: debits {entry.total_debit}, "
            f"credits {entry.total_credit}."
        )

    return EditOutcome(entry=entry, warnings=warnings)


def unknown_accounts_for_run(db: Session, run: BookkeepingRun) -> list[str]:
    """Every account referenced by a run's entries that is not on the client's chart.

    Used by the validation gate. Returns [] when the client has no chart, because a
    missing chart is a configuration gap rather than a defect in the run's work.
    """
    chart = chart_for(db, run.client_ref)
    if not chart:
        return []

    by_code = {account.code: account for account in chart}
    unknown: set[str] = set()
    for entry in db.scalars(select(JournalEntry).where(JournalEntry.run_id == run.id)):
        for line in entry.lines:
            if line.account_code and line.account_code in by_code:
                continue
            if resolve(chart, line.account_code, line.account_name) is None:
                label = " ".join(
                    part for part in (line.account_code, line.account_name) if part
                )
                if label:
                    unknown.add(label)
    return sorted(unknown)


def accounts_for_prompt(db: Session, client_ref: str, limit: int = 400) -> list[Account]:
    """The chart as the engine should see it: active accounts, in code order."""
    return chart_for(db, client_ref)[:limit]
