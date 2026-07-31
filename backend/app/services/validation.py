"""The validation gate from core workflow item 6.

There is one gate and this is it. It is evaluated twice — once when a run finishes, and
again when a package is generated for upload — and those two evaluations must agree about
what "valid" means, so they are literally the same function rather than two versions of
one that drift.

The second evaluation is the one that matters. A run's verdict is a snapshot from the
moment it finished; between then and upload a reviewer resolves flags, corrects entries and
approves work. A gate that read the run's stored verdict would refuse packages whose
problems had already been fixed, and — worse — would pass packages whose flags were opened
afterwards. So the gate always recomputes from current state, and `evaluate` takes the
rows rather than a cached answer.

Every check is reported, passing or failing. A validation record listing three failures
tells a reviewer less than one listing eight checks of which three failed: the second says
what was actually examined.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.fiscal import FiscalPeriod
from app.models.run import (
    BookkeepingRun,
    FlagKind,
    FlagStatus,
    JournalEntry,
    ReviewFlag,
    ReviewStatus,
)
from app.services.accounts import chart_for
from app.services.entries import unknown_accounts_for_run
from app.services.trial_balance import tie_out


def evaluate(
    run: BookkeepingRun,
    entries: list[JournalEntry],
    flags: list[ReviewFlag],
    threshold: Decimal,
    extra_checks: list[dict] | None = None,
) -> dict:
    """Run every check. Returns the record stored on the run and on the package.

    Only *open* flags count against a package. A resolved flag is a problem somebody dealt
    with, and continuing to block on it would mean the resolve button did nothing.
    """
    open_flags = [flag for flag in flags if flag.status is FlagStatus.OPEN]

    unbalanced = [entry for entry in entries if not entry.balances]
    blocking = [flag for flag in open_flags if flag.is_blocking]
    unreadable = [flag for flag in open_flags if flag.kind is FlagKind.UNREADABLE_FILE]
    unknown = [flag for flag in open_flags if flag.kind is FlagKind.UNKNOWN_ACCOUNT]
    missing = [flag for flag in open_flags if flag.kind is FlagKind.MISSING_DOCUMENT]
    rejected = [entry for entry in entries if entry.review_status is ReviewStatus.REJECTED]

    # The threshold decides what needs a person to look at it. Once a person has looked and
    # either approved or rejected the entry, it has done its job: an approved entry carries
    # a reviewer's judgement, which is worth more than the model's own uncertainty, and a
    # rejected one is already counted by the check above. Holding an approved entry against
    # the threshold forever would mean a low-confidence run could never be uploaded no
    # matter how carefully it was reviewed — which would make human review pointless in
    # exactly the case it exists for.
    below = [
        entry
        for entry in entries
        if entry.confidence < threshold and entry.review_status is ReviewStatus.PENDING
    ]

    checks = [
        {
            "check": "Journal entries balance",
            "passed": not unbalanced,
            "detail": (
                "All entries balance"
                if not unbalanced
                else f"{len(unbalanced)} entry/entries do not balance"
            ),
        },
        {
            "check": "Entries were prepared",
            "passed": bool(entries),
            "detail": f"{len(entries)} entry/entries prepared",
        },
        {
            "check": "Required documents are present",
            "passed": not missing,
            "detail": (
                "Nothing recorded as missing"
                if not missing
                else f"{len(missing)} document(s) flagged as missing or not analysed"
            ),
        },
        {
            "check": "All required files were readable",
            "passed": not unreadable,
            "detail": (
                "Every document was readable"
                if not unreadable
                else f"{len(unreadable)} file(s) could not be read"
            ),
        },
        {
            "check": "No blocking unknown items remain",
            "passed": not unknown,
            "detail": (
                "No unknown accounts" if not unknown else f"{len(unknown)} unknown account(s)"
            ),
        },
        {
            "check": "No unresolved human flags",
            "passed": not blocking,
            "detail": (
                "Nothing blocking"
                if not blocking
                else f"{len(blocking)} blocking flag(s) open"
            ),
        },
        {
            "check": "No entries were rejected by a reviewer",
            "passed": not rejected,
            "detail": (
                "No entries rejected"
                if not rejected
                else f"{len(rejected)} entry/entries rejected and still in the package"
            ),
        },
        {
            "check": f"AI confidence meets the {threshold} threshold",
            "passed": not below,
            "detail": (
                "All entries meet the threshold"
                if not below
                else f"{len(below)} entry/entries below threshold"
            ),
        },
        {
            "check": "Treatment is explainable from the prior year",
            "passed": run.prior_year_package_id is not None,
            "detail": run.baseline_reason,
        },
        *(extra_checks or []),
    ]

    return {
        "checks": checks,
        "passed": all(check["passed"] for check in checks),
        "evaluated_at": datetime.now(UTC).isoformat(),
    }


def evaluate_run(db: Session, run: BookkeepingRun) -> dict:
    """Re-run the gate against the run's current rows.

    Entries and flags are queried rather than read off `run.journal_entries` and
    `run.flags`. The session is configured with `expire_on_commit=False`, so a relationship
    loaded earlier in the same session keeps its old contents after a commit elsewhere —
    and a gate that reads a cached collection is not recomputing anything, it is
    re-reporting whatever was true when the object was first loaded. Since the entire
    purpose of this function is to answer "what is true *now*", it has to ask the database.
    """
    threshold = (
        Decimal(str(run.confidence_threshold))
        if run.confidence_threshold is not None
        else Decimal("0")
    )
    entries = list(
        db.scalars(select(JournalEntry).where(JournalEntry.run_id == run.id).order_by(
            JournalEntry.id
        ))
    )
    flags = list(db.scalars(select(ReviewFlag).where(ReviewFlag.run_id == run.id)))
    return evaluate(run, entries, flags, threshold, extra_checks=_ledger_checks(db, run))


def _ledger_checks(db: Session, run: BookkeepingRun) -> list[dict]:
    """The checks that need the client's chart, periods and trial balances.

    Kept out of `evaluate` so that function stays a pure function of the rows it is given
    and can be tested without a database. These need one.

    A check that *cannot* be performed passes, with a detail saying why. The alternative —
    failing every client whose prior year is not in this system — would make the gate fire
    constantly for a reason nobody can act on, and a gate that always fails is a gate
    everybody learns to ignore.
    """
    period = db.get(FiscalPeriod, run.fiscal_period_id) if run.fiscal_period_id else None

    off_chart = unknown_accounts_for_run(db, run)
    result = tie_out(db, run.client_ref, period)

    return [
        {
            "check": "Every account is on the client's chart",
            "passed": not off_chart,
            "detail": (
                "No chart of accounts is loaded for this client"
                if not chart_for(db, run.client_ref)
                else "Every account posted to is on the chart"
                if not off_chart
                else f"{len(off_chart)} account(s) not on the chart: "
                + ", ".join(off_chart[:5])
                + ("…" if len(off_chart) > 5 else "")
            ),
        },
        {
            "check": "Opening balances agree with the prior year",
            # An unperformed check does not fail. See the docstring.
            "passed": result.agrees or not result.checked,
            "detail": result.summary,
        },
    ]
