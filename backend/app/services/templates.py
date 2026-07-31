"""Defining standard year-end entries and applying them to a run.

Applying a template creates an ordinary pending journal entry. That is the whole point of
the design: the entry it produces goes through the same review, the same editing, the same
balance check and the same validation gate as anything the model prepared, so templates
add no second path for anything to be wrong in.

The entry is marked as coming from a template rather than from a document, and its
confidence is recorded as 1.0 — not because a machine was certain, but because no machine
was involved: a person wrote this entry once and asked for it again. Leaving it at zero
would drag the run's average confidence down and trip the threshold for work nobody had
any doubt about.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entry_template import EntryTemplate, EntryTemplateLine, TemplateScope
from app.models.fiscal import FiscalPeriod
from app.models.run import BookkeepingRun, JournalEntry, JournalLine
from app.models.user import User
from app.services.accounts import chart_for, resolve

ZERO = Decimal("0.00")


class TemplateError(ValueError):
    """A template could not be saved or applied."""


@dataclass
class LineDraft:
    account_code: str = ""
    account_name: str = ""
    debit: Decimal | None = None
    credit: Decimal | None = None
    description: str = ""


@dataclass
class ApplyOutcome:
    entry: JournalEntry
    warnings: list[str] = field(default_factory=list)


def available(db: Session, client_ref: str) -> list[EntryTemplate]:
    """Templates that apply to a client: its own, plus the firm-wide set.

    A client's own templates come first, because where a firm has a standard entry and a
    client has their own version of it, the client's is the one that applies.
    """
    own = list(
        db.scalars(
            select(EntryTemplate)
            .where(
                EntryTemplate.scope == TemplateScope.CLIENT,
                EntryTemplate.client_ref == client_ref,
                EntryTemplate.is_active.is_(True),
            )
            .order_by(EntryTemplate.name)
        )
    )
    firm = list(
        db.scalars(
            select(EntryTemplate)
            .where(
                EntryTemplate.scope == TemplateScope.FIRM_WIDE,
                EntryTemplate.is_active.is_(True),
            )
            .order_by(EntryTemplate.name)
        )
    )
    return own + firm


def _validate(lines: list[LineDraft]) -> None:
    if not lines:
        raise TemplateError("A template needs at least one line.")
    for index, line in enumerate(lines, start=1):
        if not (line.account_code or line.account_name):
            raise TemplateError(f"Line {index} has no account.")
        if line.debit and line.credit:
            raise TemplateError(
                f"Line {index} has both a debit and a credit. Split it into two lines."
            )
        for label, amount in (("debit", line.debit), ("credit", line.credit)):
            if amount is not None and amount < ZERO:
                raise TemplateError(
                    f"Line {index} has a negative {label}. Put it on the other side instead."
                )


def create(
    db: Session,
    *,
    name: str,
    scope: TemplateScope,
    client_ref: str,
    lines: list[LineDraft],
    description: str = "",
    memo: str = "",
    actor: User | None = None,
) -> EntryTemplate:
    if not name.strip():
        raise TemplateError("A template needs a name.")
    if scope is TemplateScope.CLIENT and not client_ref:
        raise TemplateError("A client template needs a client.")
    _validate(lines)

    template = EntryTemplate(
        name=name.strip()[:200],
        scope=scope,
        client_ref=client_ref if scope is TemplateScope.CLIENT else "",
        description=description,
        memo=memo.strip()[:400],
        created_by_id=actor.id if actor else None,
    )
    _replace_lines(template, lines)
    db.add(template)
    db.flush()
    return template


def update(
    db: Session,
    template: EntryTemplate,
    *,
    lines: list[LineDraft] | None = None,
    **fields,
) -> EntryTemplate:
    if lines is not None:
        _validate(lines)
        _replace_lines(template, lines)
    for key, value in fields.items():
        if value is not None:
            setattr(template, key, value)
    db.flush()
    return template


def _replace_lines(template: EntryTemplate, lines: list[LineDraft]) -> None:
    template.lines.clear()
    for position, line in enumerate(lines):
        template.lines.append(
            EntryTemplateLine(
                position=position,
                account_code=line.account_code[:60],
                account_name=line.account_name[:300],
                debit=line.debit,
                credit=line.credit,
                description=line.description,
            )
        )


def apply(
    db: Session,
    template: EntryTemplate,
    run: BookkeepingRun,
    *,
    actor: User | None = None,
    entry_date: str = "",
) -> ApplyOutcome:
    """Create a pending journal entry on a run from a template.

    The entry defaults to the period end, which is when a year-end adjusting entry
    belongs — not to today, which is whenever somebody happened to run this.
    """
    if template.scope is TemplateScope.CLIENT and template.client_ref != run.client_ref:
        raise TemplateError(
            f"{template.name!r} belongs to another client and cannot be applied here."
        )

    period = db.get(FiscalPeriod, run.fiscal_period_id) if run.fiscal_period_id else None
    if period is not None and period.is_locked:
        raise TemplateError(
            f"{period.label or 'That period'} is locked, so no entry can be added to it."
        )

    when = entry_date or (period.end_date.isoformat() if period else "")
    warnings: list[str] = []

    chart = chart_for(db, run.client_ref)
    entry = JournalEntry(
        run_id=run.id,
        entry_date=when,
        memo=template.memo or template.name,
        source_document_name=f"Standard entry: {template.name}",
        # A person wrote this, so there is no model uncertainty to record. See the module
        # docstring for why this is 1 rather than 0.
        confidence=Decimal("1.000"),
    )

    unknown: list[str] = []
    for line in template.lines:
        match = resolve(chart, line.account_code, line.account_name) if chart else None
        if chart and match is None:
            unknown.append(
                " ".join(part for part in (line.account_code, line.account_name) if part)
            )
        entry.lines.append(
            JournalLine(
                account_code=match.code if match else line.account_code,
                account_name=match.name if match else line.account_name,
                debit=line.debit or ZERO,
                credit=line.credit or ZERO,
                description=line.description,
            )
        )

    db.add(entry)

    template.times_applied += 1
    template.last_applied_at = datetime.now(UTC)
    db.flush()

    if not template.is_complete:
        warnings.append(
            "Some lines on this template have no amount. The entry was created with them "
            "at zero — fill them in before approving it."
        )
    if not entry.balances:
        warnings.append(
            f"The entry does not balance: debits {entry.total_debit}, "
            f"credits {entry.total_credit}."
        )
    if unknown:
        warnings.append(
            "Not on this client's chart of accounts: " + ", ".join(sorted(set(unknown)))
        )
    if period is None:
        warnings.append(
            "This run has no fiscal period, so the entry has no date. Set one before "
            "approving it."
        )

    return ApplyOutcome(entry=entry, warnings=warnings)
