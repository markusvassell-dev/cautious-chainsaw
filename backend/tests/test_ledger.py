"""Fiscal periods, the chart of accounts, and correcting a prepared entry.

These are the three things an accountant needs before this system can be used on a live
file. The tests are written from that angle: not "does the model store a date" but "can
somebody doing a year-end actually do the thing they need to do, and are they stopped from
doing the thing that would be wrong".
"""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.engine import start_run
from app.ai.prompts import describe_chart
from app.models.account import Account, AccountType
from app.models.audit import AuditAction, AuditEvent
from app.models.client import Client
from app.models.fiscal import FiscalPeriod
from app.models.run import FlagKind, JournalEntry, ReviewFlag, ReviewStatus
from app.models.trial_balance import TrialBalance, TrialBalanceKind
from app.models.work_item import WorkItem
from app.services.accounts import import_chart, resolve
from app.services.entries import EntryEditError, LineInput, edit_entry
from app.services.fiscal import (
    FiscalPeriodError,
    create_period,
    lock,
    prior_period,
    propose_next,
)
from app.services.trial_balance import (
    ZERO,
    build_working,
    import_trial_balance,
    parse_amount,
    tie_out,
)
from tests.test_ai_engine import (  # noqa: F401
    CLIENT,
    StubModel,
    minimal_payload,
    with_documents,
    work_item,
)
from tests.test_extraction import make_xlsx


def csv_chart(rows: list[list[str]]) -> bytes:
    return "\n".join(",".join(cell for cell in row) for row in rows).encode()


STANDARD_CHART = [
    ["Code", "Name", "Type"],
    ["1000", "Bank", "Asset"],
    ["1200", "Accounts receivable", "Asset"],
    ["2000", "Accounts payable", "Liability"],
    ["3000", "Retained earnings", "Equity"],
    ["4000", "Sales", "Revenue"],
    ["6100", "Bank charges", "Expense"],
    ["6200", "Interest", "Expense"],
]


def load_chart(db: Session, client_ref: str = CLIENT) -> list[Account]:
    import_chart(db, client_ref, csv_chart(STANDARD_CHART), filename="chart.csv")
    db.commit()
    return list(db.scalars(select(Account).where(Account.client_ref == client_ref)))


# --- Fiscal periods -------------------------------------------------------


def test_a_full_year_is_not_a_short_year(db: Session) -> None:
    period = create_period(
        db, CLIENT, start_date=date(2024, 10, 1), end_date=date(2025, 9, 30)
    )
    assert period.days == 365
    assert period.is_short_year is False
    assert period.label == "FY2025"


def test_a_first_year_stub_is_recognised_as_short(db: Session) -> None:
    """A March incorporation with a December year end has a nine-month first year.

    Worth surfacing: a short year prorates both the CCA claim and the small business
    deduction, so treating it as twelve months overstates both.
    """
    period = create_period(
        db, CLIENT, start_date=date(2025, 3, 15), end_date=date(2025, 12, 31)
    )
    assert period.is_short_year is True
    assert "short year" in period.label


def test_periods_cannot_overlap(db: Session) -> None:
    """A transaction has to fall in exactly one year, or the year's revenue has two answers."""
    create_period(db, CLIENT, start_date=date(2024, 1, 1), end_date=date(2024, 12, 31))
    db.commit()

    with pytest.raises(FiscalPeriodError, match="overlaps"):
        create_period(db, CLIENT, start_date=date(2024, 6, 1), end_date=date(2025, 5, 31))


def test_a_period_longer_than_53_weeks_is_refused(db: Session) -> None:
    """s.249(1) caps a taxation year at 53 weeks. Longer is a typo, not an unusual year."""
    with pytest.raises(FiscalPeriodError, match="53 weeks"):
        create_period(db, CLIENT, start_date=date(2024, 1, 1), end_date=date(2025, 6, 30))


def test_a_period_must_end_after_it_starts(db: Session) -> None:
    with pytest.raises(FiscalPeriodError, match="end after"):
        create_period(db, CLIENT, start_date=date(2025, 12, 31), end_date=date(2025, 1, 1))


def test_two_adjacent_years_do_not_count_as_overlapping(db: Session) -> None:
    """The boundary case: one ends 31 Dec, the next starts 1 Jan."""
    create_period(db, CLIENT, start_date=date(2024, 1, 1), end_date=date(2024, 12, 31))
    second = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()
    assert second.id is not None
    assert prior_period(db, second).end_date == date(2024, 12, 31)


def test_the_next_period_is_proposed_from_the_last_one_and_the_year_end(db: Session) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme", fiscal_year_end="09-30"))
    create_period(db, CLIENT, start_date=date(2023, 10, 1), end_date=date(2024, 9, 30))
    db.commit()

    start, end = propose_next(db, CLIENT)
    assert start == date(2024, 10, 1)  # the day after the last period ended
    assert end == date(2025, 9, 30)


def test_nothing_is_proposed_without_history_or_a_year_end(db: Session) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme", fiscal_year_end=""))
    db.commit()
    assert propose_next(db, CLIENT) is None


# --- The chart of accounts ------------------------------------------------


def test_a_chart_imports_from_a_csv(db: Session) -> None:
    result = import_chart(db, CLIENT, csv_chart(STANDARD_CHART), filename="chart.csv")
    db.commit()

    assert result.created == 7
    accounts = db.scalars(select(Account).where(Account.client_ref == CLIENT)).all()
    assert {account.code for account in accounts} == {
        "1000", "1200", "2000", "3000", "4000", "6100", "6200"
    }
    bank = next(account for account in accounts if account.code == "1000")
    assert bank.type is AccountType.ASSET
    assert bank.is_debit_normal is True


def test_a_chart_imports_from_an_xlsx_with_the_headers_a_package_exports(
    db: Session,
) -> None:
    """QuickBooks and Sage do not agree on column names, and nobody will retype a file."""
    data = make_xlsx(
        [
            ["Account Number", "Account Name", "Account Type"],
            ["4000", "Consulting revenue", "Income"],
            ["6100", "Bank charges", "Other Expense"],
            ["1000", "Chequing", "Bank"],
        ],
        sheet_name="Accounts",
    )
    result = import_chart(db, CLIENT, data, filename="coa.xlsx")
    db.commit()

    assert result.created == 3
    by_code = {a.code: a for a in db.scalars(select(Account))}
    assert by_code["4000"].type is AccountType.REVENUE  # "Income"
    assert by_code["6100"].type is AccountType.EXPENSE  # "Other Expense"
    assert by_code["1000"].type is AccountType.ASSET  # "Bank"


def test_reimporting_updates_rather_than_duplicating(db: Session) -> None:
    """Accounts existing entries point at must keep their identity across a re-import."""
    import_chart(db, CLIENT, csv_chart(STANDARD_CHART), filename="chart.csv")
    db.commit()
    original_id = db.scalar(select(Account).where(Account.code == "6100")).id

    revised = [row[:] for row in STANDARD_CHART]
    revised[6][1] = "Bank charges and fees"  # renamed
    revised.append(["6300", "Office", "Expense"])  # added
    result = import_chart(db, CLIENT, csv_chart(revised), filename="chart.csv")
    db.commit()

    assert result.created == 1
    assert result.updated == 1
    assert db.scalar(select(Account).where(Account.code == "6100")).id == original_id
    assert db.scalar(select(Account).where(Account.code == "6100")).name == "Bank charges and fees"


def test_accounts_missing_from_a_reimport_are_kept_by_default(db: Session) -> None:
    """A filtered export is far more common than a genuine deletion."""
    import_chart(db, CLIENT, csv_chart(STANDARD_CHART), filename="chart.csv")
    db.commit()

    import_chart(db, CLIENT, csv_chart(STANDARD_CHART[:3]), filename="partial.csv")
    db.commit()

    still_active = db.scalars(select(Account).where(Account.is_active.is_(True))).all()
    assert len(still_active) == 7


def test_a_file_with_no_recognisable_columns_reports_rather_than_guessing(db: Session) -> None:
    result = import_chart(
        db, CLIENT, csv_chart([["Widget", "Colour"], ["a", "b"]]), filename="wrong.csv"
    )
    assert result.total == 0
    assert any("Could not find" in warning for warning in result.warnings)


def test_a_missing_type_column_is_warned_about_not_silently_defaulted(db: Session) -> None:
    result = import_chart(
        db, CLIENT, csv_chart([["Code", "Name"], ["6100", "Bank charges"]]), filename="c.csv"
    )
    assert result.created == 1
    assert any("no account type" in warning.lower() for warning in result.warnings)


@pytest.mark.parametrize(
    ("code", "name"),
    [
        ("6100", ""),  # by code
        ("", "Bank charges"),  # by exact name
        ("", "bank charges"),  # case
        ("", "Bank Charges."),  # punctuation
        ("", "6100 Bank charges"),  # the whole label, as a model often writes it
    ],
)
def test_an_account_resolves_however_it_was_written(db: Session, code: str, name: str) -> None:
    chart = load_chart(db)
    match = resolve(chart, code, name)
    assert match is not None and match.code == "6100"


def test_a_near_miss_does_not_resolve(db: Session) -> None:
    """Booking to "Repairs" when the chart says "Repairs and maintenance" is a judgement.

    Fuzzy matching would make that judgement silently, and a wrong account nobody was
    told about is worse than an unmatched one that raises a flag.
    """
    chart = load_chart(db)
    assert resolve(chart, "", "Bank charge") is None
    assert resolve(chart, "", "Charges") is None


def test_the_chart_is_rendered_for_the_prompt_grouped_by_type(db: Session) -> None:
    chart = load_chart(db)
    rendered = describe_chart(chart)
    assert "## Asset" in rendered and "## Expense" in rendered
    assert "6100\tBank charges" in rendered
    assert "Post only to these accounts" in rendered


# --- Correcting a journal entry -------------------------------------------


def prepared_entry(db: Session, item: WorkItem) -> JournalEntry:
    """A finished run with one entry: $240 to bank charges."""
    start_run(db, item, model=StubModel())
    db.commit()
    return db.scalars(select(JournalEntry)).one()


def test_an_entry_can_be_split_across_two_accounts(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """The correction that made this whole feature necessary.

    The model books $240 to bank charges. It is really $190 of charges and $50 of
    interest. Before this, the only option was to reject the entry and lose the date,
    memo, citation and the balancing line with it.
    """
    load_chart(db)
    entry = prepared_entry(db, with_documents)

    outcome = edit_entry(
        db,
        entry,
        actor=None,
        lines=[
            LineInput(account_code="6100", debit=Decimal("190.00")),
            LineInput(account_code="6200", debit=Decimal("50.00")),
            LineInput(account_code="1000", credit=Decimal("240.00")),
        ],
        note="Split the bank charge: $50 of it is interest.",
    )
    db.commit()

    assert len(outcome.entry.lines) == 3
    assert outcome.entry.balances
    assert outcome.entry.total_debit == Decimal("240.00")
    assert [line.account_name for line in outcome.entry.lines] == [
        "Bank charges", "Interest", "Bank"
    ]


def test_the_models_original_proposal_is_kept(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """"What did the AI actually say, before anyone touched it?" has to stay answerable."""
    entry = prepared_entry(db, with_documents)
    original_first_account = entry.lines[0].account_name

    edit_entry(
        db,
        entry,
        actor=None,
        lines=[
            LineInput(account_name="Something else", debit=Decimal("240.00")),
            LineInput(account_name="Bank", credit=Decimal("240.00")),
        ],
    )
    db.commit()

    assert entry.original_proposal is not None
    assert entry.original_proposal["lines"][0]["account_name"] == original_first_account
    assert entry.was_edited


def test_a_second_edit_does_not_overwrite_the_original(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """There is only ever one machine answer, and the first snapshot is it."""
    entry = prepared_entry(db, with_documents)
    original = entry.lines[0].account_name

    for account in ("First correction", "Second correction"):
        edit_entry(
            db,
            entry,
            actor=None,
            lines=[
                LineInput(account_name=account, debit=Decimal("240.00")),
                LineInput(account_name="Bank", credit=Decimal("240.00")),
            ],
        )
        db.commit()

    assert entry.original_proposal["lines"][0]["account_name"] == original
    assert entry.lines[0].account_name == "Second correction"


def test_correcting_an_approved_entry_returns_it_to_pending(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """The earlier sign-off was about different figures, so it cannot stand."""
    entry = prepared_entry(db, with_documents)
    entry.review_status = ReviewStatus.APPROVED
    db.commit()

    outcome = edit_entry(
        db,
        entry,
        actor=None,
        lines=[
            LineInput(account_name="Bank charges", debit=Decimal("100.00")),
            LineInput(account_name="Bank", credit=Decimal("100.00")),
        ],
    )
    db.commit()

    assert entry.review_status is ReviewStatus.PENDING
    assert entry.reviewed_at is None
    assert any("returned it to pending" in warning for warning in outcome.warnings)


def test_an_edit_into_a_locked_period_is_refused(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A filed year does not change because somebody had the entry open in another tab."""
    period = create_period(
        db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31)
    )
    lock(db, period, actor=None, note="T2 filed 2026-03-01.")
    db.commit()

    entry = prepared_entry(db, with_documents)
    with pytest.raises(EntryEditError, match="locked"):
        edit_entry(db, entry, actor=None, memo="Trying to change a filed year")


def test_an_unbalanced_correction_is_allowed_but_reported(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Somebody part-way through a correction should be told, not refused."""
    entry = prepared_entry(db, with_documents)
    outcome = edit_entry(
        db,
        entry,
        actor=None,
        lines=[
            LineInput(account_name="Bank charges", debit=Decimal("240.00")),
            LineInput(account_name="Bank", credit=Decimal("200.00")),
        ],
    )
    db.commit()

    assert entry.balances is False
    assert any("does not balance" in warning for warning in outcome.warnings)


def test_a_line_with_both_a_debit_and_a_credit_is_refused(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    entry = prepared_entry(db, with_documents)
    with pytest.raises(EntryEditError, match="both a debit and a credit"):
        edit_entry(
            db,
            entry,
            actor=None,
            lines=[LineInput(account_name="A", debit=Decimal("10"), credit=Decimal("10"))],
        )


def test_a_negative_amount_is_refused_with_the_reason(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A negative debit is a credit, and writing it as one keeps the entry readable."""
    entry = prepared_entry(db, with_documents)
    with pytest.raises(EntryEditError, match="negative"):
        edit_entry(
            db,
            entry,
            actor=None,
            lines=[LineInput(account_name="A", debit=Decimal("-10"))],
        )


def test_posting_off_chart_warns_without_blocking_the_correction(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """The chart may be a day out of date; the accountant is not."""
    load_chart(db)
    entry = prepared_entry(db, with_documents)

    outcome = edit_entry(
        db,
        entry,
        actor=None,
        lines=[
            LineInput(account_name="Staff amenities", debit=Decimal("240.00")),
            LineInput(account_code="1000", credit=Decimal("240.00")),
        ],
    )
    db.commit()

    assert entry.lines[0].account_name == "Staff amenities"  # the edit went through
    assert any("not on this client's chart" in w.lower() for w in outcome.warnings)


def test_an_edit_takes_the_charts_spelling_of_the_account(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Two spellings of one account is the problem a chart exists to solve."""
    load_chart(db)
    entry = prepared_entry(db, with_documents)

    edit_entry(
        db,
        entry,
        actor=None,
        lines=[
            LineInput(account_name="bank CHARGES", debit=Decimal("240.00")),
            LineInput(account_name="Bank", credit=Decimal("240.00")),
        ],
    )
    db.commit()

    assert entry.lines[0].account_name == "Bank charges"
    assert entry.lines[0].account_code == "6100"


# --- What the engine does with a chart and a period -----------------------


def test_the_prompt_carries_the_chart_and_the_period(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    load_chart(db)
    create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    model = StubModel()
    start_run(db, with_documents, model=model)

    prompt = model.prompts[0]
    assert "# Chart of accounts" in prompt
    assert "6100\tBank charges" in prompt
    assert "2025-01-01 to 2025-12-31" in prompt
    assert "POST ONLY TO IT" in model.systems[0]


def test_an_account_off_the_chart_is_flagged_as_blocking(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """An entry posted to an account the client's ledger does not contain cannot be imported."""
    load_chart(db)
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31",
                "memo": "Invented account",
                "confidence": 0.9,
                "lines": [
                    {"account_name": "Staff amenities", "debit": 240.00},
                    {"account_name": "Bank", "account_code": "1000", "credit": 240.00},
                ],
            }
        ]
    )
    outcome = start_run(db, with_documents, model=StubModel(payload))

    unknown = db.scalars(
        select(ReviewFlag).where(ReviewFlag.kind == FlagKind.UNKNOWN_ACCOUNT)
    ).all()
    assert len(unknown) == 1
    assert "Staff amenities" in unknown[0].title
    assert unknown[0].is_blocking
    assert outcome.run.status.value == "needs_review"


def test_no_chart_means_no_unknown_account_flags(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A missing chart is a configuration gap, not a defect in this run's work."""
    start_run(db, with_documents, model=StubModel())
    assert (
        db.scalars(select(ReviewFlag).where(ReviewFlag.kind == FlagKind.UNKNOWN_ACCOUNT)).all()
        == []
    )


def test_an_entry_dated_outside_the_period_is_flagged(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Dated after the year end it belongs to next year; before it, to a filed one."""
    create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2026-04-15",
                "memo": "Next year's invoice",
                "confidence": 0.95,
                "lines": [
                    {"account_name": "Bank charges", "debit": 100.00},
                    {"account_name": "Bank", "credit": 100.00},
                ],
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))

    flags = db.scalars(select(ReviewFlag)).all()
    outside = [flag for flag in flags if "outside the period" in flag.title]
    assert len(outside) == 1
    assert outside[0].is_blocking


def test_an_entry_inside_the_period_is_not_flagged(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    start_run(db, with_documents, model=StubModel())  # the stub dates entries 2025-03-31
    flags = db.scalars(select(ReviewFlag)).all()
    assert [flag for flag in flags if "outside the period" in flag.title] == []


# --- API ------------------------------------------------------------------


def test_a_reviewer_can_add_and_lock_a_period(
    admin_client: TestClient, db: Session
) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme", fiscal_year_end="12-31"))
    db.commit()

    created = admin_client.post(
        f"/api/clients/{CLIENT}/periods",
        json={"start_date": "2025-01-01", "end_date": "2025-12-31"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["is_short_year"] is False

    period_id = created.json()["id"]
    locked = admin_client.post(
        f"/api/clients/{CLIENT}/periods/{period_id}/lock", json={"note": "T2 filed."}
    )
    assert locked.status_code == 200
    assert locked.json()["status"] == "locked"
    assert locked.json()["locked_by_email"] == "admin@example.com"


def test_only_an_admin_can_reopen_a_locked_period(
    staff_client: TestClient, db: Session
) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme"))
    period = create_period(
        db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31)
    )
    lock(db, period, actor=None)
    db.commit()

    refused = staff_client.post(
        f"/api/clients/{CLIENT}/periods/{period.id}/unlock", json={"note": "let me in"}
    )
    assert refused.status_code == 403


def test_an_overlapping_period_is_refused_by_the_api_with_a_readable_reason(
    admin_client: TestClient, db: Session
) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme"))
    create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    clash = admin_client.post(
        f"/api/clients/{CLIENT}/periods",
        json={"start_date": "2025-06-01", "end_date": "2026-05-31"},
    )
    assert clash.status_code == 409
    assert "overlap" in clash.json()["detail"].lower()


def test_the_chart_uploads_through_the_api_and_is_audited(
    admin_client: TestClient, db: Session
) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme"))
    db.commit()

    response = admin_client.post(
        f"/api/clients/{CLIENT}/accounts/import",
        files={"file": ("chart.csv", io.BytesIO(csv_chart(STANDARD_CHART)), "text/csv")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["created"] == 7

    listed = admin_client.get(f"/api/clients/{CLIENT}/accounts").json()
    assert len(listed) == 7

    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.CHART_IMPORTED)
    ).one()
    assert event.detail["created"] == 7


def test_a_duplicate_account_code_is_refused(admin_client: TestClient, db: Session) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme"))
    db.commit()
    body = {"code": "6100", "name": "Bank charges", "type": "expense"}

    assert admin_client.post(f"/api/clients/{CLIENT}/accounts", json=body).status_code == 201
    clash = admin_client.post(f"/api/clients/{CLIENT}/accounts", json=body)
    assert clash.status_code == 409
    assert "already exists" in clash.json()["detail"]


def test_editing_an_entry_through_the_api_is_audited_separately_from_review(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Approving the model's work and changing it are different acts."""
    load_chart(db)
    entry = prepared_entry(db, with_documents)

    response = admin_client.patch(
        f"/api/journal-entries/{entry.id}",
        json={
            "lines": [
                {"account_code": "6100", "debit": "190.00"},
                {"account_code": "6200", "debit": "50.00"},
                {"account_code": "1000", "credit": "240.00"},
            ],
            "note": "Split out the interest.",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["entry"]["lines"]) == 3
    assert body["warnings"] == []

    edited = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.JOURNAL_ENTRY_EDITED)
    ).one()
    assert edited.detail["line_count"] == 3
    # Metadata only: no account name or amount reaches the trail that gets exported.
    assert "190.00" not in str(edited.detail)
    assert "Bank charges" not in str(edited.detail)


def test_staff_cannot_edit_a_journal_entry(
    staff_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    entry = prepared_entry(db, with_documents)
    response = staff_client.patch(
        f"/api/journal-entries/{entry.id}", json={"memo": "not allowed"}
    )
    assert response.status_code == 403


def test_a_correction_can_be_saved_as_a_rule_in_the_same_request(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A separate step is a step people skip, and the correction recurs next month."""
    load_chart(db)
    entry = prepared_entry(db, with_documents)

    response = admin_client.patch(
        f"/api/journal-entries/{entry.id}",
        json={
            "lines": [
                {"account_code": "6200", "debit": "240.00"},
                {"account_code": "1000", "credit": "240.00"},
            ],
            "note": "These are interest, not bank charges.",
            "save_as_rule": {
                "scope": "client",
                "match_text": "Bank fee",
                "account_name": "Interest",
                "account_code": "6200",
            },
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["rule_id"] is not None


# --- The trial balance ----------------------------------------------------


def tb_csv(rows: list[list[str]]) -> bytes:
    return "\n".join(",".join(cell for cell in row) for row in rows).encode()


CLIENT_TB = [
    ["Code", "Name", "Debit", "Credit"],
    ["1000", "Bank", "5000.00", ""],
    ["1200", "Accounts receivable", "2000.00", ""],
    ["2000", "Accounts payable", "", "1500.00"],
    ["3000", "Retained earnings", "", "3000.00"],
    ["4000", "Sales", "", "10000.00"],
    ["6100", "Bank charges", "7500.00", ""],
]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1234.56", Decimal("1234.56")),
        ("1,234.56", Decimal("1234.56")),
        ("$1,234.56", Decimal("1234.56")),
        ("(1,234.56)", Decimal("-1234.56")),  # accounting's negative
        ("1234.56-", Decimal("-1234.56")),  # trailing minus
        ("-1234.56", Decimal("-1234.56")),
        ("", Decimal("0.00")),
        ("n/a", Decimal("0.00")),
    ],
)
def test_money_parses_the_ways_a_package_writes_it(text: str, expected: Decimal) -> None:
    assert parse_amount(text) == expected


def test_a_trial_balance_imports_and_balances(db: Session) -> None:
    load_chart(db)
    period = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    trial_balance, warnings = import_trial_balance(
        db, CLIENT, tb_csv(CLIENT_TB), period=period, filename="tb.csv"
    )
    db.commit()

    assert len(trial_balance.lines) == 6
    assert trial_balance.total_debit == Decimal("14500.00")
    assert trial_balance.total_credit == Decimal("14500.00")
    assert trial_balance.balances
    assert warnings == []


def test_a_trial_balance_that_does_not_balance_says_so(db: Session) -> None:
    """A trial balance that does not balance is not a trial balance."""
    load_chart(db)
    rows = [row[:] for row in CLIENT_TB]
    rows[1][2] = "5100.00"  # Bank up by 100, nothing to match it

    _, warnings = import_trial_balance(db, CLIENT, tb_csv(rows), filename="tb.csv")
    db.commit()
    assert any("does not balance" in warning for warning in warnings)
    assert any("100" in warning for warning in warnings)


def test_a_single_signed_balance_column_is_understood(db: Session) -> None:
    """Plenty of exports give one signed column rather than a debit/credit pair."""
    load_chart(db)
    rows = [
        ["Code", "Name", "Balance"],
        ["1000", "Bank", "5000.00"],
        ["4000", "Sales", "(5000.00)"],
    ]
    trial_balance, warnings = import_trial_balance(db, CLIENT, tb_csv(rows), filename="tb.csv")
    db.commit()

    by_code = {line.account_code: line for line in trial_balance.lines}
    assert by_code["1000"].debit == Decimal("5000.00")
    assert by_code["4000"].credit == Decimal("5000.00")
    assert trial_balance.balances
    assert any("single balance column" in warning for warning in warnings)


def test_reimporting_replaces_rather_than_doubling(db: Session) -> None:
    """A client re-sending their TB is correcting it, not adding a second one."""
    load_chart(db)
    period = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    import_trial_balance(db, CLIENT, tb_csv(CLIENT_TB), period=period, filename="tb.csv")
    db.commit()
    import_trial_balance(db, CLIENT, tb_csv(CLIENT_TB), period=period, filename="tb-v2.csv")
    db.commit()

    held = db.scalars(select(TrialBalance).where(TrialBalance.client_ref == CLIENT)).all()
    assert len(held) == 1
    assert held[0].source_filename == "tb-v2.csv"


def test_an_account_not_on_the_chart_is_reported_on_import(db: Session) -> None:
    load_chart(db)
    rows = [
        ["Code", "Name", "Debit", "Credit"],
        ["9999", "Mystery account", "100.00", ""],
        ["1000", "Bank", "", "100.00"],
    ]
    _, warnings = import_trial_balance(db, CLIENT, tb_csv(rows), filename="tb.csv")
    db.commit()
    assert any("not on this client's chart" in warning for warning in warnings)
    assert any("9999" in warning for warning in warnings)


def test_the_working_trial_balance_adds_the_adjustments_to_the_client_figures(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Unadjusted + adjustments = adjusted. The year-end working paper, in one table."""
    load_chart(db)
    period = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()
    import_trial_balance(db, CLIENT, tb_csv(CLIENT_TB), period=period, filename="tb.csv")
    db.commit()

    # The stub books 240.00 Dr bank charges / Cr bank.
    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    working = build_working(db, outcome.run)
    by_code = {line.account_code: line for line in working.lines}

    assert by_code["6100"].unadjusted_debit == Decimal("7500.00")
    assert by_code["6100"].adjustment_debit == Decimal("240.00")
    assert by_code["6100"].adjusted_debit == Decimal("7740.00")
    assert by_code["6100"].was_adjusted

    # Untouched accounts carry straight through.
    assert by_code["4000"].adjusted_credit == Decimal("10000.00")
    assert by_code["4000"].was_adjusted is False

    # And the whole thing still balances, because the entry did.
    assert working.balances


def test_the_working_paper_says_when_there_is_no_client_trial_balance(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Adjustments alone are not a working paper, and it should not pretend otherwise."""
    load_chart(db)
    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    working = build_working(db, outcome.run)
    assert working.has_unadjusted is False
    assert any("No client trial balance" in note for note in working.notes)


def test_only_approved_entries_reach_the_package(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A package for upload should reflect the work a reviewer accepted."""
    load_chart(db)
    period = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()
    import_trial_balance(db, CLIENT, tb_csv(CLIENT_TB), period=period, filename="tb.csv")
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    pending = build_working(db, outcome.run, approved_only=True)
    assert {line.account_code: line for line in pending.lines}["6100"].adjustment_debit == ZERO

    for entry in db.scalars(select(JournalEntry)):
        entry.review_status = ReviewStatus.APPROVED
    db.commit()

    approved = build_working(db, outcome.run, approved_only=True)
    assert {line.account_code: line for line in approved.lines}["6100"].adjustment_debit == (
        Decimal("240.00")
    )


# --- Tying opening balances back to last year -----------------------------


def two_periods(db: Session) -> tuple[FiscalPeriod, FiscalPeriod]:
    first = create_period(db, CLIENT, start_date=date(2024, 1, 1), end_date=date(2024, 12, 31))
    second = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()
    return first, second


def test_matching_opening_balances_tie_out(db: Session) -> None:
    load_chart(db)
    last_year, this_year = two_periods(db)

    import_trial_balance(db, CLIENT, tb_csv(CLIENT_TB), period=last_year, filename="2024.csv")
    db.commit()

    # Last year's balance sheet accounts, carried forward as this year's opening.
    opening = [
        ["Code", "Name", "Debit", "Credit"],
        ["1000", "Bank", "5000.00", ""],
        ["1200", "Accounts receivable", "2000.00", ""],
        ["2000", "Accounts payable", "", "1500.00"],
        ["3000", "Retained earnings", "", "3000.00"],
    ]
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(opening),
        period=this_year,
        kind=TrialBalanceKind.OPENING,
        filename="opening.csv",
    )
    db.commit()

    result = tie_out(db, CLIENT, this_year)
    assert result.checked
    assert result.agrees, result.summary
    assert result.differences == []


def test_a_broken_opening_balance_is_caught_with_the_account_and_the_difference(
    db: Session,
) -> None:
    """The first thing an accountant checks, and the one that invalidates everything after it."""
    load_chart(db)
    last_year, this_year = two_periods(db)

    import_trial_balance(db, CLIENT, tb_csv(CLIENT_TB), period=last_year, filename="2024.csv")
    db.commit()

    opening = [
        ["Code", "Name", "Debit", "Credit"],
        ["1000", "Bank", "5250.00", ""],  # 250 more than last year closed at
        ["1200", "Accounts receivable", "2000.00", ""],
        ["2000", "Accounts payable", "", "1500.00"],
        ["3000", "Retained earnings", "", "3000.00"],
    ]
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(opening),
        period=this_year,
        kind=TrialBalanceKind.OPENING,
        filename="opening.csv",
    )
    db.commit()

    result = tie_out(db, CLIENT, this_year)
    assert result.checked
    assert not result.agrees
    assert len(result.differences) == 1
    difference = result.differences[0]
    assert difference.account_code == "1000"
    assert difference.difference == Decimal("250.00")
    assert "do not agree" in result.summary


def test_revenue_and_expense_accounts_are_not_expected_to_carry_forward(
    db: Session,
) -> None:
    """They close to retained earnings. Comparing them would flag every profitable account."""
    load_chart(db)
    last_year, this_year = two_periods(db)

    import_trial_balance(db, CLIENT, tb_csv(CLIENT_TB), period=last_year, filename="2024.csv")
    db.commit()

    # No 4000 Sales or 6100 Bank charges in the opening balances, correctly.
    opening = [
        ["Code", "Name", "Debit", "Credit"],
        ["1000", "Bank", "5000.00", ""],
        ["1200", "Accounts receivable", "2000.00", ""],
        ["2000", "Accounts payable", "", "1500.00"],
        ["3000", "Retained earnings", "", "3000.00"],
    ]
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(opening),
        period=this_year,
        kind=TrialBalanceKind.OPENING,
        filename="opening.csv",
    )
    db.commit()

    result = tie_out(db, CLIENT, this_year)
    assert result.agrees, result.summary


def test_a_tie_out_that_cannot_be_performed_says_why_rather_than_failing(db: Session) -> None:
    """Failing every client whose prior year is not held here would train people to ignore it."""
    load_chart(db)
    period = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    result = tie_out(db, CLIENT, period)
    assert result.checked is False
    assert result.reason
    assert "earliest period" in result.reason


def test_the_gate_reports_the_tie_out_and_does_not_fail_when_it_cannot_run(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    load_chart(db)
    create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    checks = {check["check"]: check for check in outcome.run.validation["checks"]}

    assert "Opening balances agree with the prior year" in checks
    assert checks["Opening balances agree with the prior year"]["passed"] is True
    assert "Every account is on the client's chart" in checks


def test_a_broken_tie_out_fails_the_gate(db: Session, with_documents: WorkItem) -> None:  # noqa: F811
    load_chart(db)
    last_year, this_year = two_periods(db)
    import_trial_balance(db, CLIENT, tb_csv(CLIENT_TB), period=last_year, filename="2024.csv")
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(
            [
                ["Code", "Name", "Debit", "Credit"],
                ["1000", "Bank", "9999.00", ""],
                ["3000", "Retained earnings", "", "9999.00"],
            ]
        ),
        period=this_year,
        kind=TrialBalanceKind.OPENING,
        filename="opening.csv",
    )
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    checks = {check["check"]: check for check in outcome.run.validation["checks"]}
    assert checks["Opening balances agree with the prior year"]["passed"] is False
    assert outcome.run.validation["passed"] is False


def test_the_workbook_carries_the_working_trial_balance(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """End to end: the sheet an accountant actually works from is in the package."""
    import openpyxl

    from app.services.outputs import generate_package

    load_chart(db)
    period = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()
    import_trial_balance(db, CLIENT, tb_csv(CLIENT_TB), period=period, filename="tb.csv")
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    package = generate_package(db, outcome.run)
    db.commit()

    from tests.test_outputs import stored_bytes

    workbook = openpyxl.load_workbook(io.BytesIO(stored_bytes(db, package)), data_only=False)
    assert "7. Working trial balance" in workbook.sheetnames

    sheet = workbook["7. Working trial balance"]
    text = "\n".join(
        str(cell.value) for row in sheet.iter_rows() for cell in row if cell.value is not None
    )
    assert "Unadjusted Dr" in text
    assert "Bank charges" in text
    assert "Opening balances" in text
