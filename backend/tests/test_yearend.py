"""Tier 2: variance, standard entries, richer rules, and who signed the file.

Written from the accountant's side of the desk. Not "does the setting persist" but
"does the system tell me the thing I would otherwise have to find by reading a trial
balance line by line, and does it stay quiet about the things I would not care about".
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
from app.models.audit import AuditAction, AuditEvent
from app.models.client import Client
from app.models.entry_template import EntryTemplate, TemplateScope
from app.models.rule import MatchField, Rule, RuleScope
from app.models.run import FlagKind, JournalEntry, ReviewFlag
from app.models.sign_off import RunSignOff, SignOffRole
from app.models.user import Role, User
from app.models.work_item import WorkItem
from app.services.clients import effective_settings
from app.services.rules import allocate
from app.services.settings import set_value
from app.services.sign_off import SignOffError, for_run, sign, withdraw
from app.services.templates import LineDraft, TemplateError, available
from app.services.templates import apply as apply_template
from app.services.templates import create as create_template
from app.services.trial_balance import import_trial_balance
from app.services.variance import compare
from tests.conftest import STAFF_PASSWORD, _make_user
from tests.test_ai_engine import (  # noqa: F401
    CLIENT,
    StubModel,
    minimal_payload,
    with_documents,
    work_item,
)
from tests.test_ledger import load_chart, tb_csv


def two_years(db: Session) -> tuple:
    from app.services.fiscal import create_period

    last = create_period(db, CLIENT, start_date=date(2024, 1, 1), end_date=date(2024, 12, 31))
    this = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()
    return last, this


PRIOR_TB = [
    ["Code", "Name", "Debit", "Credit"],
    ["1000", "Bank", "5000.00", ""],
    ["4000", "Sales", "", "100000.00"],
    ["6100", "Bank charges", "1000.00", ""],
    ["6200", "Interest", "94000.00", ""],
]


# --- Prior-year variance --------------------------------------------------


def test_a_large_movement_is_flagged(db: Session, with_documents: WorkItem) -> None:  # noqa: F811
    """The case the confidence threshold could never catch.

    Sales fall by $60,000. The model may be entirely confident about every entry it made,
    and the fall is still the first thing an accountant needs to see.
    """
    load_chart(db)
    last, this = two_years(db)
    import_trial_balance(db, CLIENT, tb_csv(PRIOR_TB), period=last, filename="2024.csv")
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(
            [
                ["Code", "Name", "Debit", "Credit"],
                ["1000", "Bank", "5000.00", ""],
                ["4000", "Sales", "", "40000.00"],
                ["6100", "Bank charges", "1050.00", ""],
                ["6200", "Interest", "33950.00", ""],
            ]
        ),
        period=this,
        filename="2025.csv",
    )
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    report = compare(
        db, outcome.run, threshold_amount=Decimal("1000"), threshold_percent=Decimal("10")
    )

    assert report.checked
    codes = {line.account_code for line in report.flagged}
    assert "4000" in codes  # sales down 60,000 (60%)
    assert "6200" in codes  # interest down 60,050
    # Bank charges moved $290 on $1,000 — 29%, but under the dollar threshold.
    assert "6100" not in codes
    assert "1000" not in codes  # unchanged


def test_both_thresholds_must_be_exceeded(db: Session, with_documents: WorkItem) -> None:  # noqa: F811
    """A dollar test alone flags every big account that drifted; a percent test alone
    flags every tiny account that doubled. The intersection is what matters."""
    load_chart(db)
    last, this = two_years(db)
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(
            [
                ["Code", "Name", "Debit", "Credit"],
                # Big account, tiny percentage move.
                ["6200", "Interest", "500000.00", ""],
                # Tiny account, huge percentage move.
                ["6100", "Bank charges", "100.00", ""],
                ["4000", "Sales", "", "500100.00"],
            ]
        ),
        period=last,
        filename="2024.csv",
    )
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(
            [
                ["Code", "Name", "Debit", "Credit"],
                ["6200", "Interest", "505000.00", ""],  # +5,000 but only 1%
                ["6100", "Bank charges", "400.00", ""],  # +300% but only $300
                ["4000", "Sales", "", "505400.00"],
            ]
        ),
        period=this,
        filename="2025.csv",
    )
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    report = compare(
        db, outcome.run, threshold_amount=Decimal("1000"), threshold_percent=Decimal("10")
    )
    codes = {line.account_code for line in report.flagged}

    assert "6200" not in codes  # over the dollars, under the percentage
    assert "6100" not in codes  # over the percentage, under the dollars


def test_a_threshold_of_zero_switches_that_test_off(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    load_chart(db)
    last, this = two_years(db)
    import_trial_balance(db, CLIENT, tb_csv(PRIOR_TB), period=last, filename="2024.csv")
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(
            [
                ["Code", "Name", "Debit", "Credit"],
                ["1000", "Bank", "5000.00", ""],
                ["4000", "Sales", "", "100000.00"],
                ["6100", "Bank charges", "1300.00", ""],  # +300, +30%
                ["6200", "Interest", "93700.00", ""],
            ]
        ),
        period=this,
        filename="2025.csv",
    )
    db.commit()
    outcome = start_run(db, with_documents, model=StubModel())

    strict = compare(
        db, outcome.run, threshold_amount=Decimal("1000"), threshold_percent=Decimal("10")
    )
    assert "6100" not in {line.account_code for line in strict.flagged}

    percent_only = compare(
        db, outcome.run, threshold_amount=Decimal("0"), threshold_percent=Decimal("10")
    )
    assert "6100" in {line.account_code for line in percent_only.flagged}


def test_a_new_account_is_described_as_new_rather_than_as_a_percentage(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A percentage change from nothing is not a number, and an account that appeared
    this year is usually more interesting than one that moved."""
    load_chart(db)
    last, this = two_years(db)
    import_trial_balance(
        db,
        CLIENT,
        tb_csv([["Code", "Name", "Debit", "Credit"], ["1000", "Bank", "5000.00", ""],
                ["3000", "Retained earnings", "", "5000.00"]]),
        period=last,
        filename="2024.csv",
    )
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(
            [
                ["Code", "Name", "Debit", "Credit"],
                ["1000", "Bank", "5000.00", ""],
                ["3000", "Retained earnings", "", "5000.00"],
                ["6200", "Interest", "9000.00", ""],
                ["4000", "Sales", "", "9000.00"],
            ]
        ),
        period=this,
        filename="2025.csv",
    )
    db.commit()
    outcome = start_run(db, with_documents, model=StubModel())

    report = compare(
        db, outcome.run, threshold_amount=Decimal("1000"), threshold_percent=Decimal("10")
    )
    interest = next(line for line in report.flagged if line.account_code == "6200")
    assert interest.is_new_account
    assert interest.percent is None


def test_variance_flags_are_raised_but_do_not_block(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A large movement is usually a real thing that happened to the business.

    Blocking the package for every one of them would make the flag worthless.
    """
    load_chart(db)
    last, this = two_years(db)
    import_trial_balance(db, CLIENT, tb_csv(PRIOR_TB), period=last, filename="2024.csv")
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(
            [
                ["Code", "Name", "Debit", "Credit"],
                ["1000", "Bank", "5000.00", ""],
                ["4000", "Sales", "", "40000.00"],
                ["6100", "Bank charges", "1000.00", ""],
                ["6200", "Interest", "34000.00", ""],
            ]
        ),
        period=this,
        filename="2025.csv",
    )
    db.commit()

    start_run(db, with_documents, model=StubModel())
    variance_flags = db.scalars(
        select(ReviewFlag).where(ReviewFlag.kind == FlagKind.PRIOR_YEAR_VARIANCE)
    ).all()

    assert variance_flags
    assert all(not flag.is_blocking for flag in variance_flags)


def test_a_client_can_set_its_own_variance_threshold(db: Session) -> None:
    """$1,000 is nothing to a manufacturer and a whole quarter to a consultancy."""
    db.add(Client(client_ref=CLIENT, name="Acme", variance_threshold_amount=25000))
    db.commit()

    resolved = effective_settings(db, CLIENT)
    assert resolved.variance_threshold_amount == Decimal("25000.00")
    assert "Acme" in resolved.variance_source


def test_the_firm_default_reaches_a_client_with_no_override(
    db: Session, admin_user: User
) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme"))
    set_value(db, "variance_threshold_amount", 2500, actor=admin_user)
    db.commit()

    resolved = effective_settings(db, CLIENT)
    assert resolved.variance_threshold_amount == Decimal("2500")
    assert resolved.variance_source == "firm default"


# --- Standard year-end entries --------------------------------------------


def amortisation_template(db: Session, **kwargs) -> EntryTemplate:
    return create_template(
        db,
        name="Amortization",
        scope=TemplateScope.CLIENT,
        client_ref=CLIENT,
        memo="Annual amortization charge",
        lines=[
            LineDraft(account_code="6100", account_name="Bank charges", debit=Decimal("5000")),
            LineDraft(account_code="1000", account_name="Bank", credit=Decimal("5000")),
        ],
        **kwargs,
    )


def test_a_template_applies_as_an_ordinary_pending_entry(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """No second review path: it arrives as an entry like any other."""
    load_chart(db)
    from app.services.fiscal import create_period

    create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    template = amortisation_template(db)
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    applied = apply_template(db, template, outcome.run)
    db.commit()

    assert applied.entry.balances
    assert applied.entry.review_status.value == "pending"
    # Dated at the period end, which is where a year-end adjusting entry belongs.
    assert applied.entry.entry_date == "2025-12-31"
    assert applied.warnings == []
    assert template.times_applied == 1


def test_a_template_with_blank_amounts_says_so_rather_than_inventing_one(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """An amortization charge is not the same figure every year. A template that had to
    carry one would either be wrong or be unusable."""
    load_chart(db)
    template = create_template(
        db,
        name="Income tax provision",
        scope=TemplateScope.CLIENT,
        client_ref=CLIENT,
        lines=[
            LineDraft(account_code="6200", account_name="Interest"),
            LineDraft(account_code="2000", account_name="Accounts payable"),
        ],
    )
    db.commit()
    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    applied = apply_template(db, template, outcome.run)
    db.commit()

    assert template.is_complete is False
    assert any("no amount" in warning for warning in applied.warnings)
    assert len(applied.entry.lines) == 2


def test_a_template_cannot_be_applied_into_a_locked_period(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    from app.services.fiscal import create_period, lock

    load_chart(db)
    period = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    template = amortisation_template(db)
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    lock(db, period, actor=None, note="Filed.")
    db.commit()

    with pytest.raises(TemplateError, match="locked"):
        apply_template(db, template, outcome.run)


def test_another_clients_template_cannot_be_applied(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    template = create_template(
        db,
        name="Someone else's entry",
        scope=TemplateScope.CLIENT,
        client_ref="OTHER-CLIENT",
        lines=[
            LineDraft(account_name="A", debit=Decimal("1")),
            LineDraft(account_name="B", credit=Decimal("1")),
        ],
    )
    db.commit()
    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    with pytest.raises(TemplateError, match="another client"):
        apply_template(db, template, outcome.run)


def test_a_clients_own_templates_come_before_the_firm_wide_set(db: Session) -> None:
    """Where a firm has a standard entry and a client has their own, the client's wins."""
    create_template(
        db,
        name="Zzz firm standard",
        scope=TemplateScope.FIRM_WIDE,
        client_ref="",
        lines=[LineDraft(account_name="A", debit=Decimal("1"))],
    )
    amortisation_template(db)
    db.commit()

    found = available(db, CLIENT)
    assert found[0].scope is TemplateScope.CLIENT
    assert found[-1].scope is TemplateScope.FIRM_WIDE


def test_a_template_line_with_both_sides_is_refused(db: Session) -> None:
    with pytest.raises(TemplateError, match="both a debit and a credit"):
        create_template(
            db,
            name="Bad",
            scope=TemplateScope.CLIENT,
            client_ref=CLIENT,
            lines=[LineDraft(account_name="A", debit=Decimal("1"), credit=Decimal("1"))],
        )


# --- Richer rules ---------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "expected"),
    [(Decimal("40"), True), (Decimal("499.99"), True), (Decimal("500"), True),
     (Decimal("500.01"), False), (Decimal("4000"), False)],
)
def test_an_amount_condition_bounds_a_rule(amount: Decimal, expected: bool) -> None:
    """"Book Staples to office supplies" is right for a $40 receipt and wrong for a
    $4,000 one that is capital."""
    rule = Rule(
        scope=RuleScope.CLIENT,
        match_field=MatchField.DESCRIPTION,
        match_text="staples",
        account_name="Office supplies",
        max_amount=Decimal("500"),
    )
    assert rule.matches("STAPLES #4471", "", amount) is expected


def test_a_rule_with_a_condition_does_not_match_when_no_amount_is_given() -> None:
    """A condition that quietly stops applying is worse than one that refuses to guess."""
    rule = Rule(
        scope=RuleScope.CLIENT,
        match_field=MatchField.DESCRIPTION,
        match_text="staples",
        account_name="Office supplies",
        min_amount=Decimal("100"),
    )
    assert rule.matches("STAPLES", "", None) is False


def test_an_inverted_amount_range_is_refused(db: Session, admin_user: User) -> None:
    from app.services.rules import RuleError, create_rule

    with pytest.raises(RuleError, match="inverted"):
        create_rule(
            db,
            scope=RuleScope.CLIENT,
            client_ref=CLIENT,
            match_text="x",
            account_name="A",
            actor=admin_user,
            min_amount=Decimal("500"),
            max_amount=Decimal("100"),
        )


@pytest.mark.parametrize(
    "amount", ["100.00", "240.00", "33.33", "0.01", "999999.99", "1000.01"]
)
def test_a_split_never_loses_or_invents_a_cent(amount: str) -> None:
    splits = [
        {"account_name": "Telephone", "percent": 60},
        {"account_name": "Shareholder loan", "percent": 40},
    ]
    shares = allocate(Decimal(amount), splits)
    assert sum(share for _, share in shares) == Decimal(amount)


def test_percentages_that_do_not_sum_to_100_are_treated_as_weights() -> None:
    """2:1 is a perfectly clear instruction, and 66.6/33.3 should not be an error."""
    shares = allocate(
        Decimal("90.00"),
        [{"account_name": "A", "percent": 2}, {"account_name": "B", "percent": 1}],
    )
    assert [share for _, share in shares] == [Decimal("60.00"), Decimal("30.00")]


def test_a_split_rule_turns_one_line_into_several(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """The phone bill that is 60% office and 40% shareholder — one transaction, two
    accounts, every month for years."""
    load_chart(db)
    from app.services.rules import create_rule

    create_rule(
        db,
        scope=RuleScope.CLIENT,
        client_ref=CLIENT,
        match_field=MatchField.DESCRIPTION,
        match_text="bell",
        account_name="Bank charges",
        actor=admin_user,
        allocations=[
            {"account_code": "6100", "account_name": "Bank charges", "percent": 60},
            {"account_code": "6200", "account_name": "Interest", "percent": 40},
        ],
    )
    db.commit()

    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31",
                "memo": "Phone bill",
                "confidence": 0.9,
                "lines": [
                    {
                        "account_name": "Bank charges",
                        "account_code": "6100",
                        "debit": 100.00,
                        "description": "BELL CANADA",
                    },
                    {"account_name": "Bank", "account_code": "1000", "credit": 100.00},
                ],
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))
    db.commit()

    entry = db.scalars(select(JournalEntry)).one()
    assert len(entry.lines) == 3  # the split line became two, plus the credit
    by_code = {line.account_code: line for line in entry.lines}
    assert by_code["6100"].debit == Decimal("60.00")
    assert by_code["6200"].debit == Decimal("40.00")
    assert entry.balances  # a split can never unbalance an entry


def test_a_single_allocation_is_not_stored_as_a_split(
    db: Session, admin_user: User
) -> None:
    """A one-line split is the ordinary case written the long way."""
    from app.services.rules import create_rule

    rule = create_rule(
        db,
        scope=RuleScope.CLIENT,
        client_ref=CLIENT,
        match_text="x",
        account_name="A",
        actor=admin_user,
        allocations=[{"account_name": "A", "percent": 100}],
    )
    db.commit()
    assert rule.allocations is None
    assert rule.is_split is False


# --- Sign-off -------------------------------------------------------------


def signed_run(db: Session, item: WorkItem):
    outcome = start_run(db, item, model=StubModel())
    db.commit()
    return outcome.run


def test_a_file_records_who_prepared_reviewed_and_signed_it(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    run = signed_run(db, with_documents)
    preparer = _make_user(db, "preparer@example.com", STAFF_PASSWORD, Role.REVIEWER)
    partner = _make_user(db, "partner@example.com", STAFF_PASSWORD, Role.ADMIN)

    sign(db, run, role=SignOffRole.PREPARER, actor=preparer)
    sign(db, run, role=SignOffRole.REVIEWER, actor=admin_user, note="Checked the AJEs.")
    sign(db, run, role=SignOffRole.PARTNER, actor=partner)
    db.commit()

    held = for_run(db, run)
    # Listed in file order, not alphabetically or by when they signed.
    assert [item.role for item in held] == [
        SignOffRole.PREPARER,
        SignOffRole.REVIEWER,
        SignOffRole.PARTNER,
    ]
    assert held[1].note == "Checked the AJEs."


def test_one_person_cannot_hold_two_capacities(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """A review you performed on your own work is not a review."""
    run = signed_run(db, with_documents)
    sign(db, run, role=SignOffRole.PREPARER, actor=admin_user)
    db.commit()

    with pytest.raises(SignOffError, match="two capacities"):
        sign(db, run, role=SignOffRole.REVIEWER, actor=admin_user)


def test_signing_again_in_the_same_capacity_updates_rather_than_duplicating(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    run = signed_run(db, with_documents)
    sign(db, run, role=SignOffRole.REVIEWER, actor=admin_user, note="First.")
    sign(db, run, role=SignOffRole.REVIEWER, actor=admin_user, note="Second.")
    db.commit()

    held = db.scalars(select(RunSignOff).where(RunSignOff.run_id == run.id)).all()
    assert len(held) == 1
    assert held[0].note == "Second."


def test_somebody_else_cannot_take_over_a_capacity(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    run = signed_run(db, with_documents)
    other = _make_user(db, "other@example.com", STAFF_PASSWORD, Role.REVIEWER)
    sign(db, run, role=SignOffRole.REVIEWER, actor=other)
    db.commit()

    with pytest.raises(SignOffError, match="already the reviewer"):
        sign(db, run, role=SignOffRole.REVIEWER, actor=admin_user)


def test_only_the_signer_or_an_admin_can_withdraw(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Anyone could otherwise quietly remove a partner's name from a file already sent."""
    run = signed_run(db, with_documents)
    partner = _make_user(db, "partner@example.com", STAFF_PASSWORD, Role.REVIEWER)
    meddler = _make_user(db, "meddler@example.com", STAFF_PASSWORD, Role.REVIEWER)
    sign(db, run, role=SignOffRole.PARTNER, actor=partner)
    db.commit()

    with pytest.raises(SignOffError, match="administrator"):
        withdraw(db, run, role=SignOffRole.PARTNER, actor=meddler)

    assert withdraw(db, run, role=SignOffRole.PARTNER, actor=partner) is True


def test_sign_off_does_not_gate_the_upload(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A partner signature does not make unbalanced entries balance.

    Sign-off is the record of responsibility, kept alongside the gate rather than in it.
    """
    load_chart(db)
    run = signed_run(db, with_documents)
    checks = {check["check"] for check in run.validation["checks"]}
    assert not any("sign" in name.lower() for name in checks)


# --- API ------------------------------------------------------------------


def test_a_template_is_created_and_applied_through_the_api(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    load_chart(db)
    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    created = admin_client.post(
        "/api/entry-templates",
        json={
            "name": "Management fee",
            "scope": "client",
            "client_ref": CLIENT,
            "memo": "Annual management fee",
            "lines": [
                {"account_code": "6100", "account_name": "Bank charges", "debit": "12000"},
                {"account_code": "2000", "account_name": "Accounts payable", "credit": "12000"},
            ],
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["balances"] is True

    applied = admin_client.post(
        f"/api/entry-templates/{created.json()['id']}/apply",
        json={"run_id": outcome.run.id},
    )
    assert applied.status_code == 200, applied.text
    assert len(applied.json()["entry"]["lines"]) == 2

    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.ENTRY_TEMPLATE_APPLIED)
    ).one()
    assert event.detail["balances"] is True


def test_signing_through_the_api_is_audited(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    response = admin_client.post(
        f"/api/runs/{outcome.run.id}/sign-off",
        json={"role": "reviewer", "note": "Checked."},
    )
    assert response.status_code == 200, response.text
    assert response.json()[0]["role"] == "reviewer"

    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.FILE_SIGNED)
    ).one()
    assert event.detail["role"] == "reviewer"


def test_the_variance_report_is_readable_through_the_api(
    staff_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    load_chart(db)
    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    body = staff_client.get(f"/api/runs/{outcome.run.id}/variance").json()
    assert "checked" in body and "summary" in body
    assert body["threshold_amount"] is not None


def test_staff_cannot_create_a_template_or_sign(
    staff_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    outcome = start_run(db, with_documents, model=StubModel())
    db.commit()

    assert staff_client.post(
        "/api/entry-templates",
        json={"name": "x", "scope": "client", "client_ref": CLIENT,
              "lines": [{"account_name": "A", "debit": "1"}]},
    ).status_code == 403
    assert staff_client.post(
        f"/api/runs/{outcome.run.id}/sign-off", json={"role": "reviewer"}
    ).status_code == 403


def test_the_workbook_carries_the_variance_and_the_sign_off(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    import openpyxl

    from app.services.outputs import generate_package
    from tests.test_outputs import stored_bytes

    load_chart(db)
    last, this = two_years(db)
    import_trial_balance(db, CLIENT, tb_csv(PRIOR_TB), period=last, filename="2024.csv")
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    sign(db, outcome.run, role=SignOffRole.REVIEWER, actor=admin_user)
    db.commit()

    package = generate_package(db, outcome.run)
    db.commit()

    workbook = openpyxl.load_workbook(io.BytesIO(stored_bytes(db, package)), data_only=False)
    assert "8. Prior-year variance" in workbook.sheetnames

    summary = "\n".join(
        str(cell.value)
        for row in workbook["1. Engagement summary"].iter_rows()
        for cell in row
        if cell.value is not None
    )
    assert "Signed off" in summary
    assert admin_user.email in summary


def test_the_report_reads_in_natural_accounting_signs(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Revenue falling must not show as a positive change.

    Balances are held debit-positive, which is right for arithmetic and unreadable in a
    report: sales of 300,000 would show as -300,000, and a drop to 180,000 as a *positive*
    change of 120,000 for a year in which the business shrank.
    """
    load_chart(db)
    last, this = two_years(db)
    import_trial_balance(db, CLIENT, tb_csv(PRIOR_TB), period=last, filename="2024.csv")
    import_trial_balance(
        db,
        CLIENT,
        tb_csv(
            [
                ["Code", "Name", "Debit", "Credit"],
                ["1000", "Bank", "5000.00", ""],
                ["4000", "Sales", "", "40000.00"],
                ["6100", "Bank charges", "1000.00", ""],
                ["6200", "Interest", "34000.00", ""],
            ]
        ),
        period=this,
        filename="2025.csv",
    )
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    report = compare(
        db, outcome.run, threshold_amount=Decimal("1000"), threshold_percent=Decimal("10")
    )
    sales = next(line for line in report.flagged if line.account_code == "4000")

    # Revenue reads positive, and falling revenue reads as a negative change.
    assert sales.prior == Decimal("100000.00")
    assert sales.current == Decimal("40000.00")
    assert sales.change == Decimal("-60000.00")

    # A debit-normal account is untouched by the flip.
    interest = next(line for line in report.flagged if line.account_code == "6200")
    assert interest.prior == Decimal("94000.00")
    assert interest.change == Decimal("-60000.00")
