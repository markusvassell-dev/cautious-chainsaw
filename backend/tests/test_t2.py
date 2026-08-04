"""Tier 3: GIFI, Schedule 8, Schedule 1, and the two year-end watches.

The tests that matter most here are the ones asserting what the system *does not* do. A
proposed Schedule 1 line is not a confirmed one; a shareholder loan in debit is reported
and not characterised; re-proposing does not overwrite a person's figure. Those are the
boundary between a tool an accountant can sign behind and one that quietly files a
position nobody chose.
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
from app.models.account import Account
from app.models.audit import AuditAction, AuditEvent
from app.models.client import Client
from app.models.fiscal import FiscalPeriod
from app.models.run import BookkeepingRun
from app.models.tax import HstReturn, ScheduleOneItem, TaxRate, TaxRole
from app.models.user import User
from app.models.work_item import WorkItem
from app.services import gifi as gifi_service
from app.services.cca import create_pool, roll_forward, schedule_eight
from app.services.fiscal import create_period
from app.services.schedule_one import (
    accounting_net_income,
    confirm,
    hst_reconciliation,
    propose,
    reconciliation,
    shareholder_loan_watch,
)
from app.services.trial_balance import import_trial_balance
from tests.test_ai_engine import (  # noqa: F401
    CLIENT,
    StubModel,
    minimal_payload,
    with_documents,
    work_item,
)
from tests.test_ledger import load_chart, tb_csv

FULL_TB = [
    ["Code", "Name", "Debit", "Credit"],
    ["1000", "Bank", "50000.00", ""],
    ["1200", "Accounts receivable", "20000.00", ""],
    ["2000", "Accounts payable", "", "15000.00"],
    ["3000", "Retained earnings", "", "25000.00"],
    ["4000", "Sales", "", "200000.00"],
    ["6100", "Bank charges", "20000.00", ""],
    ["6200", "Interest", "150000.00", ""],
]


def prepared(db: Session, item: WorkItem) -> BookkeepingRun:
    load_chart(db)
    period = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()
    import_trial_balance(db, CLIENT, tb_csv(FULL_TB), period=period, filename="tb.csv")
    db.commit()
    outcome = start_run(db, item, model=StubModel())
    db.commit()
    return outcome.run


def tag(db: Session, code: str, role: TaxRole) -> Account:
    account = db.scalar(select(Account).where(Account.code == code))
    account.tax_role = role
    db.commit()
    return account


# --- GIFI -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "kind", "expected"),
    [
        ("Bank", "asset", "1000"),
        ("Accounts receivable", "asset", "1060"),
        ("Accounts payable", "liability", "2600"),
        ("Retained earnings", "equity", "3600"),
        ("Sales", "revenue", "8000"),
        ("Bank charges", "expense", "8710"),
        ("Meals and entertainment", "expense", "8520"),
        ("Salaries and wages", "expense", "9060"),
        ("Amortization", "expense", "9280"),
    ],
)
def test_a_gifi_code_is_suggested_for_a_common_account(
    name: str, kind: str, expected: str
) -> None:
    from app.models.account import AccountType

    account = Account(client_ref=CLIENT, code="X", name=name, type=AccountType(kind))
    suggestion = gifi_service.suggest(account)
    assert suggestion is not None and suggestion.code == expected


def test_a_suggestion_never_crosses_schedules() -> None:
    """An expense cannot take a balance sheet code however the words read.

    "Interest income" and "Interest expense" both contain "interest"; only one of them
    belongs on Schedule 125.
    """
    from app.models.account import AccountType

    expense = Account(
        client_ref=CLIENT, code="X", name="Interest expense", type=AccountType.EXPENSE
    )
    suggestion = gifi_service.suggest(expense)
    assert suggestion is not None
    assert suggestion.schedule == gifi_service.INCOME_STATEMENT


def test_the_longest_hint_wins() -> None:
    """"Interest income" is more specific than "interest" and must not lose to it."""
    from app.models.account import AccountType

    account = Account(
        client_ref=CLIENT, code="X", name="Interest income", type=AccountType.REVENUE
    )
    assert gifi_service.suggest(account).code == "8090"


def test_any_four_digit_code_is_accepted() -> None:
    """The built-in list is a convenience, not a constraint on what can be filed."""
    assert gifi_service.is_valid_code("9999")  # not in our subset
    assert not gifi_service.is_valid_code("999")
    assert not gifi_service.is_valid_code("abcd")


def test_the_gifi_trial_balance_groups_and_balances(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    for code, gifi in (
        ("1000", "1000"), ("1200", "1060"), ("2000", "2600"),
        ("3000", "3600"), ("4000", "8000"), ("6100", "8710"), ("6200", "8710"),
    ):
        db.scalar(select(Account).where(Account.code == code)).gifi_code = gifi
    db.commit()

    report = gifi_service.build(db, run)
    assert report.is_complete
    assert report.balances
    # Two accounts share GIFI 8710 and are added together, which is the point of GIFI.
    combined = next(group for group in report.groups if group.code == "8710")
    assert len(combined.accounts) == 2


def test_unmapped_accounts_are_named_rather_than_dropped(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A total that silently excludes three accounts is worse than one that names them."""
    run = prepared(db, with_documents)
    db.scalar(select(Account).where(Account.code == "1000")).gifi_code = "1000"
    db.commit()

    report = gifi_service.build(db, run)
    assert not report.is_complete
    assert any("Sales" in label for label in report.unmapped)


# --- Schedule 8 -----------------------------------------------------------


def test_the_half_year_rule_halves_the_first_year_claim(db: Session) -> None:
    """Class 8 at 20%: a $10,000 addition gets CCA on $5,000, not $10,000."""
    pool = create_pool(
        db, CLIENT, period=None, class_code="8", opening_ucc=Decimal("0"),
        additions=Decimal("10000"),
    )
    assert pool.rate_percent == Decimal("20")
    assert pool.cca_base == Decimal("5000.00")
    assert pool.maximum_cca == Decimal("1000.00")
    assert pool.closing_ucc == Decimal("9000.00")


def test_an_enhanced_first_year_factor_increases_the_claim(db: Session) -> None:
    """The Accelerated Investment Incentive, expressed as a factor the accountant sets."""
    pool = create_pool(
        db, CLIENT, period=None, class_code="8",
        additions=Decimal("10000"), first_year_factor=Decimal("1.5"),
    )
    # 10,000 × 1.5 × 20% = 3,000, against 1,000 under the half-year rule.
    assert pool.cca_base == Decimal("15000.00")
    assert pool.maximum_cca == Decimal("3000.00")


def test_an_existing_pool_gets_no_first_year_adjustment_without_additions(
    db: Session,
) -> None:
    pool = create_pool(db, CLIENT, period=None, class_code="8", opening_ucc=Decimal("9000"))
    assert pool.first_year_adjustment == Decimal("0.00")
    assert pool.maximum_cca == Decimal("1800.00")  # 20% of 9,000


def test_claiming_less_than_the_maximum_is_respected(db: Session) -> None:
    """A corporation with a loss usually claims nil to preserve the UCC.

    A system that always claimed the maximum would make that decision silently, every
    year, for every client.
    """
    pool = create_pool(db, CLIENT, period=None, class_code="8", opening_ucc=Decimal("10000"))
    assert pool.cca_claimed == Decimal("2000.00")

    pool.claim_override = Decimal("0")
    assert pool.cca_claimed == Decimal("0.00")
    assert pool.closing_ucc == Decimal("10000.00")  # the pool is preserved


def test_a_claim_above_the_maximum_is_capped(db: Session) -> None:
    """Not a decision, an error — and an uncapped one produces a schedule that does not foot."""
    pool = create_pool(db, CLIENT, period=None, class_code="8", opening_ucc=Decimal("10000"))
    pool.claim_override = Decimal("99999")
    assert pool.cca_claimed == pool.maximum_cca


def test_disposals_exceeding_the_pool_are_reported(db: Session) -> None:
    """Recapture territory. Reported, never concluded — the characterisation is not ours."""
    pool = create_pool(
        db, CLIENT, period=None, class_code="10",
        opening_ucc=Decimal("5000"), disposals=Decimal("8000"),
    )
    assert pool.is_negative
    assert pool.ucc_before_cca == Decimal("0.00")  # floored, not negative


def test_pools_roll_forward_into_the_next_year(db: Session) -> None:
    """The most mechanical and most annually-repeated step on a Schedule 8."""
    last = create_period(db, CLIENT, start_date=date(2024, 1, 1), end_date=date(2024, 12, 31))
    this = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    create_pool(db, CLIENT, period=last, class_code="8", opening_ucc=Decimal("10000"))
    create_pool(db, CLIENT, period=last, class_code="50", opening_ucc=Decimal("4000"))
    db.commit()

    created = roll_forward(db, CLIENT, from_period=last, to_period=this)
    db.commit()

    assert len(created) == 2
    rolled = {pool.class_code: pool for pool in schedule_eight(db, CLIENT, this).pools}
    assert rolled["8"].opening_ucc == Decimal("8000.00")  # 10,000 less 20%
    assert rolled["50"].opening_ucc == Decimal("1800.00")  # 4,000 less 55%


def test_rolling_forward_twice_does_not_duplicate_or_overwrite(db: Session) -> None:
    last = create_period(db, CLIENT, start_date=date(2024, 1, 1), end_date=date(2024, 12, 31))
    this = create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    create_pool(db, CLIENT, period=last, class_code="8", opening_ucc=Decimal("10000"))
    db.commit()

    roll_forward(db, CLIENT, from_period=last, to_period=this)
    db.commit()
    # Somebody then enters additions in the new year.
    schedule_eight(db, CLIENT, this).pools[0].additions = Decimal("5000")
    db.commit()

    again = roll_forward(db, CLIENT, from_period=last, to_period=this)
    db.commit()

    assert again == []
    pools = schedule_eight(db, CLIENT, this).pools
    assert len(pools) == 1
    assert pools[0].additions == Decimal("5000.00")  # the work survived


# --- Schedule 1 -----------------------------------------------------------


def test_accounting_income_comes_from_the_trial_balance(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    # Sales 200,000 less bank charges 20,000 and interest 150,000, less the run's own
    # 240 bank charge entry.
    assert accounting_net_income(db, run) == Decimal("30000.00")


def test_a_proposed_line_is_not_a_confirmed_one(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """The distinction the whole design turns on."""
    run = prepared(db, with_documents)
    tag(db, "6200", TaxRole.AMORTIZATION)

    propose(db, run)
    db.commit()

    report = reconciliation(db, run)
    amortization = next(item for item in report.items if item.line_key == "amortization")
    assert amortization.amount == Decimal("150000.00")
    assert amortization.is_confirmed is False
    assert report.is_complete is False
    assert "provisional" in report.status


def test_confirming_a_line_records_who_did_it(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    tag(db, "6200", TaxRole.AMORTIZATION)
    propose(db, run)
    db.commit()

    item = db.scalar(
        select(ScheduleOneItem).where(ScheduleOneItem.line_key == "amortization")
    )
    confirm(db, item, actor=admin_user, amount=Decimal("148000"), note="Excludes the ROU asset.")
    db.commit()

    assert item.is_confirmed
    assert item.confirmed_by_id == admin_user.id
    assert item.amount == Decimal("148000")
    assert reconciliation(db, run).is_complete


def test_reproposing_never_overwrites_a_confirmed_figure(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """A person's figure survives the system running its suggestions again."""
    run = prepared(db, with_documents)
    tag(db, "6200", TaxRole.AMORTIZATION)
    propose(db, run)
    db.commit()

    item = db.scalar(
        select(ScheduleOneItem).where(ScheduleOneItem.line_key == "amortization")
    )
    confirm(db, item, actor=admin_user, amount=Decimal("1"))
    db.commit()

    propose(db, run)
    db.commit()
    db.refresh(item)
    assert item.amount == Decimal("1.00")


def test_confirming_a_different_figure_rewrites_the_basis(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """A working paper must not carry arithmetic that contradicts the number beside it."""
    run = prepared(db, with_documents)
    tag(db, "6100", TaxRole.MEALS_AND_ENTERTAINMENT)
    propose(db, run)
    db.commit()

    item = db.scalar(select(ScheduleOneItem).where(ScheduleOneItem.line_key == "meals_50"))
    proposed_basis = item.basis
    assert "10,000.00" in proposed_basis  # 20,000 halved

    confirm(db, item, actor=admin_user, amount=Decimal("9500"))
    db.commit()

    # The old arithmetic no longer stands alone beside a different figure.
    assert item.basis != proposed_basis
    assert item.basis.startswith("Entered by hand.")
    # But what the system worked out is kept — that a person disagreed is the reviewable
    # fact, and it is lost if confirming simply overwrites.
    assert "10,000.00" in item.basis
    assert item.proposed_amount == Decimal("10000.00")
    assert item.amount == Decimal("9500.00")
    assert item.is_overridden


def test_confirming_the_proposed_figure_leaves_the_basis_alone(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """Agreeing with the proposal is not an override, and must not read like one."""
    run = prepared(db, with_documents)
    tag(db, "6100", TaxRole.MEALS_AND_ENTERTAINMENT)
    propose(db, run)
    db.commit()

    item = db.scalar(select(ScheduleOneItem).where(ScheduleOneItem.line_key == "meals_50"))
    proposed_basis = item.basis

    confirm(db, item, actor=admin_user, amount=Decimal("10000.00"))
    db.commit()

    assert item.basis == proposed_basis
    assert "Entered by hand" not in item.basis
    assert item.is_overridden is False
    assert item.is_confirmed


def test_confirming_twice_does_not_nest_the_override_note(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """Changing your mind twice records one override, not one wrapped inside another."""
    run = prepared(db, with_documents)
    tag(db, "6100", TaxRole.MEALS_AND_ENTERTAINMENT)
    propose(db, run)
    db.commit()

    item = db.scalar(select(ScheduleOneItem).where(ScheduleOneItem.line_key == "meals_50"))
    confirm(db, item, actor=admin_user, amount=Decimal("9500"))
    db.commit()
    confirm(db, item, actor=admin_user, amount=Decimal("9000"))
    db.commit()

    assert item.basis.count("Entered by hand.") == 1
    # Still the system's figure that is quoted, not the intermediate one.
    assert "10,000.00" in item.basis
    assert "9,500.00" not in item.basis
    assert item.amount == Decimal("9000.00")


def test_meals_are_proposed_at_half(db: Session, with_documents: WorkItem) -> None:  # noqa: F811
    """s.67.1 denies half — and the guidance says to check before confirming."""
    run = prepared(db, with_documents)
    tag(db, "6100", TaxRole.MEALS_AND_ENTERTAINMENT)
    propose(db, run)
    db.commit()

    meals = next(
        item for item in reconciliation(db, run).items if item.line_key == "meals_50"
    )
    # 20,000 of bank charges, halved. The run's own 240 entry is still pending, and the
    # worksheet is built from approved entries only — a tax figure must not move because
    # somebody has an unreviewed entry open.
    assert meals.amount == Decimal("10000.00")
    assert meals.is_confirmed is False
    # The basis shows the arithmetic in the same format as the amount column.
    assert "× 0.5 = 10,000.00" in meals.basis


def test_a_line_with_no_tagged_account_says_how_to_fix_it(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    propose(db, run)
    db.commit()

    amortization = next(
        item for item in reconciliation(db, run).items if item.line_key == "amortization"
    )
    assert amortization.amount == Decimal("0.00")
    assert "tagged" in amortization.basis


def test_the_cca_line_is_pulled_from_schedule_8(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    period = db.get(FiscalPeriod, run.fiscal_period_id)
    create_pool(db, CLIENT, period=period, class_code="8", opening_ucc=Decimal("10000"))
    db.commit()

    propose(db, run)
    db.commit()

    cca = next(item for item in reconciliation(db, run).items if item.line_key == "cca")
    assert cca.amount == Decimal("2000.00")
    assert cca.is_addition is False


def test_the_reconciliation_adds_up(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    tag(db, "6200", TaxRole.AMORTIZATION)
    propose(db, run)
    db.commit()

    report = reconciliation(db, run)
    assert report.income_for_tax == (
        report.accounting_income + report.additions - report.deductions
    )


def test_nil_lines_do_not_demand_confirmation(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Demanding confirmation of every zero trains people to confirm without looking."""
    run = prepared(db, with_documents)
    propose(db, run)
    db.commit()

    report = reconciliation(db, run)
    assert all(item.amount != Decimal("0") for item in report.unconfirmed)


# --- The two watches ------------------------------------------------------


def test_a_shareholder_loan_in_debit_is_reported_not_characterised(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """The highest-risk account on an owner-managed balance sheet."""
    run = prepared(db, with_documents)
    tag(db, "1200", TaxRole.SHAREHOLDER_LOAN)  # 20,000 debit

    watch = shareholder_loan_watch(db, run)
    assert watch.checked
    assert watch.has_debit_balance
    assert "15(2)" in watch.summary
    # Reported, not concluded: the summary says what to check, not what the answer is.
    assert "depends on" in watch.summary


def test_a_shareholder_loan_in_credit_is_not_flagged(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A corporation owing its shareholder is the ordinary direction and not a s.15(2) issue."""
    run = prepared(db, with_documents)
    tag(db, "2000", TaxRole.SHAREHOLDER_LOAN)  # 15,000 credit

    watch = shareholder_loan_watch(db, run)
    assert watch.checked
    assert watch.has_debit_balance is False


def test_the_watch_says_how_to_turn_it_on_when_nothing_is_tagged(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    watch = shareholder_loan_watch(db, run)
    assert watch.checked is False
    assert "Tag one" in watch.reason


def test_hst_filed_is_compared_with_hst_per_books(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    tag(db, "2000", TaxRole.HST_COLLECTED)  # 15,000 credit
    tag(db, "1200", TaxRole.HST_INPUT_TAX_CREDIT)  # 20,000 debit
    db.add(
        HstReturn(
            client_ref=CLIENT,
            period_id=run.fiscal_period_id,
            collected_filed=Decimal("15000"),
            itc_filed=Decimal("20000"),
        )
    )
    db.commit()

    report = hst_reconciliation(db, run)
    assert report.checked
    assert report.agrees, report.summary


def test_an_hst_difference_is_reported_with_the_likely_causes(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    tag(db, "2000", TaxRole.HST_COLLECTED)
    tag(db, "1200", TaxRole.HST_INPUT_TAX_CREDIT)
    db.add(
        HstReturn(
            client_ref=CLIENT,
            period_id=run.fiscal_period_id,
            collected_filed=Decimal("12000"),
            itc_filed=Decimal("20000"),
        )
    )
    db.commit()

    report = hst_reconciliation(db, run)
    assert not report.agrees
    # Books show 15,000 collected against 12,000 filed, so the ledger carries 3,000 more
    # HST than the returns account for.
    assert report.net_books == Decimal("-5000.00")
    assert report.net_filed == Decimal("-8000.00")
    assert report.difference == Decimal("3000.00")
    assert "wrong period" in report.summary
    # The prose sits beside a column of formatted figures, so it is formatted the same
    # way. "3000.00" next to "3,000.00" reads as two different numbers.
    assert "3,000.00" in report.summary
    assert "3000.00" not in report.summary.replace("3,000.00", "")


# --- API ------------------------------------------------------------------


def test_gifi_suggestions_are_offered_and_applied_explicitly(
    admin_client: TestClient, db: Session
) -> None:
    """An account-id to code mapping, not "apply everything" — confirming each is the point."""
    db.add(Client(client_ref=CLIENT, name="Acme"))
    load_chart(db)

    offered = admin_client.get(f"/api/gifi/suggestions/{CLIENT}").json()
    assert len(offered) >= 5

    first = offered[0]
    applied = admin_client.post(
        f"/api/gifi/apply/{CLIENT}", json={str(first["account_id"]): first["suggested_code"]}
    )
    assert applied.status_code == 200
    assert applied.json() == 1

    account = db.get(Account, first["account_id"])
    db.refresh(account)
    assert account.gifi_code == first["suggested_code"]

    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.GIFI_MAPPED)
    ).one()
    assert event.detail["changed"] == 1


def test_a_non_gifi_code_is_refused(admin_client: TestClient, db: Session) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme"))
    load_chart(db)
    account = db.scalar(select(Account).where(Account.code == "1000"))

    response = admin_client.post(f"/api/gifi/apply/{CLIENT}", json={str(account.id): "12"})
    assert response.status_code == 400
    assert "four digits" in response.json()["detail"]


def test_the_schedule_8_api_creates_and_updates_a_pool(
    admin_client: TestClient, db: Session
) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme"))
    create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    created = admin_client.post(
        f"/api/clients/{CLIENT}/cca",
        json={"class_code": "8", "opening_ucc": "10000", "additions": "5000"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    # 10,000 + 5,000 with the half-year rule on the addition: base 12,500 at 20%.
    assert Decimal(body["maximum_cca"]) == Decimal("2500.00")

    claimed_nil = admin_client.patch(
        f"/api/clients/{CLIENT}/cca/{body['id']}", json={"claim_override": "0"}
    )
    assert Decimal(claimed_nil.json()["cca_claimed"]) == Decimal("0.00")
    assert Decimal(claimed_nil.json()["closing_ucc"]) == Decimal("15000.00")


def test_a_duplicate_cca_class_is_refused(admin_client: TestClient, db: Session) -> None:
    db.add(Client(client_ref=CLIENT, name="Acme"))
    create_period(db, CLIENT, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    db.commit()

    body = {"class_code": "8"}
    assert admin_client.post(f"/api/clients/{CLIENT}/cca", json=body).status_code == 201
    clash = admin_client.post(f"/api/clients/{CLIENT}/cca", json=body)
    assert clash.status_code == 409


def test_confirming_a_schedule_1_line_through_the_api_is_audited(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    tag(db, "6200", TaxRole.AMORTIZATION)

    proposed = admin_client.post(f"/api/runs/{run.id}/schedule-1/propose")
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["is_complete"] is False

    item_id = next(
        item["id"] for item in proposed.json()["items"] if item["line_key"] == "amortization"
    )
    confirmed = admin_client.post(f"/api/runs/{run.id}/schedule-1/{item_id}/confirm", json={})
    assert confirmed.status_code == 200
    assert confirmed.json()["is_complete"] is True

    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.SCHEDULE_ONE_CONFIRMED)
    ).one()
    assert event.detail["line_key"] == "amortization"
    # Metadata only: the figure is client financial data and stays out of the trail.
    assert "150000" not in str(event.detail)


RATE_BODY = {
    "jurisdiction": "ON",
    "tax_year": 2025,
    "kind": "small_business",
    "rate_percent": "3.2",
}


def test_staff_cannot_set_a_tax_rate(staff_client: TestClient) -> None:
    """Rates are firm-wide reference figures, so changing one is an admin act.

    In its own test because `staff_client` and `admin_client` share one TestClient, and
    asking for both in one test just logs the second one in over the first.
    """
    assert staff_client.put("/api/tax-rates", json=RATE_BODY).status_code == 403


def test_an_admin_sets_a_tax_rate_and_setting_it_again_updates_it(
    admin_client: TestClient, db: Session
) -> None:
    body = RATE_BODY
    created = admin_client.put("/api/tax-rates", json=body)
    assert created.status_code == 200, created.text
    assert created.json()["jurisdiction"] == "ON"

    # Setting it again updates rather than duplicating.
    admin_client.put("/api/tax-rates", json={**body, "rate_percent": "3.5"})
    rates = db.scalars(select(TaxRate)).all()
    assert len(rates) == 1
    assert rates[0].rate_percent == Decimal("3.500")


def test_staff_cannot_change_a_cca_pool_or_confirm_a_line(
    staff_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    run = prepared(db, with_documents)
    assert staff_client.post(
        f"/api/clients/{CLIENT}/cca", json={"class_code": "8"}
    ).status_code == 403
    assert staff_client.post(f"/api/runs/{run.id}/schedule-1/propose").status_code == 403


def test_the_workbook_carries_the_gifi_and_the_tax_worksheets(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """End to end: what an accountant opens after the run finishes."""
    import openpyxl

    from app.services.outputs import generate_package
    from tests.test_outputs import stored_bytes

    run = prepared(db, with_documents)
    tag(db, "6200", TaxRole.AMORTIZATION)
    tag(db, "1200", TaxRole.SHAREHOLDER_LOAN)
    db.scalar(select(Account).where(Account.code == "4000")).gifi_code = "8000"
    create_pool(
        db,
        CLIENT,
        period=db.get(FiscalPeriod, run.fiscal_period_id),
        class_code="8",
        opening_ucc=Decimal("10000"),
    )
    propose(db, run)
    db.commit()

    package = generate_package(db, run)
    db.commit()

    workbook = openpyxl.load_workbook(io.BytesIO(stored_bytes(db, package)), data_only=False)
    assert "9. GIFI trial balance" in workbook.sheetnames
    assert "10. Tax worksheets" in workbook.sheetnames

    text = "\n".join(
        str(cell.value)
        for row in workbook["10. Tax worksheets"].iter_rows()
        for cell in row
        if cell.value is not None
    )
    assert "Schedule 8" in text
    assert "Schedule 1" in text
    # An unconfirmed figure must never read as a final one.
    assert "NOT CONFIRMED" in text
    assert "15(2)" in text


def test_the_working_trial_balance_is_served_not_only_written_to_excel(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Every T2 figure derives from this, so it has to be checkable on screen.

    It was reachable only by generating and downloading the workbook, which meant
    "where did that number come from" could not be answered without leaving the app.
    """
    run = prepared(db, with_documents)
    db.commit()

    response = admin_client.get(f"/api/runs/{run.id}/working-trial-balance")
    assert response.status_code == 200
    body = response.json()

    # The three column pairs a working paper needs, and a total that foots.
    assert body["lines"], "the working trial balance came back with no lines"
    first = body["lines"][0]
    for column in (
        "unadjusted_debit",
        "unadjusted_credit",
        "adjustment_debit",
        "adjustment_credit",
        "adjusted_debit",
        "adjusted_credit",
        "was_adjusted",
    ):
        assert column in first
    assert body["balances"] is True, body["out_by"]
    assert Decimal(body["adjusted_debit"]) == Decimal(body["adjusted_credit"])
