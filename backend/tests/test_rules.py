"""Rule learning (Phase 6).

The rules that matter here are the ones that protect a firm from its own automation:
a firm-wide rule cannot apply until an admin approves it, a narrower scope always beats a
broader one, and editing never destroys the version that explains what an earlier run did.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.engine import start_run
from app.models.audit import AuditAction, AuditEvent
from app.models.rule import MatchField, Rule, RuleScope, RuleStatus
from app.models.run import AIDecision, DecisionOrigin, JournalEntry
from app.models.user import User
from app.models.work_item import WorkItem
from app.services.rules import (
    RuleError,
    create_rule,
    decide_rule,
    describe_for_prompt,
    live_rules,
    resolve,
    retire_rule,
    revise_rule,
    version_history,
)
from tests.test_ai_engine import (  # noqa: F401
    StubModel,
    minimal_payload,
    with_documents,
    work_item,
)

CLIENT = "ACME"


def make_rule(db: Session, actor: User, **kwargs) -> Rule:
    defaults = {
        "scope": RuleScope.CLIENT,
        "match_text": "stripe",
        "account_name": "Bank charges",
        "account_code": "6100",
        "client_ref": CLIENT,
    }
    defaults.update(kwargs)
    rule = create_rule(db, actor=actor, **defaults)
    db.commit()
    return rule


# --- Scope and approval ---------------------------------------------------


def test_a_firm_wide_rule_starts_proposed_even_when_an_admin_creates_it(
    db: Session, admin_user: User
) -> None:
    """Approval is always a separate recorded act, not an accident of who was logged in."""
    rule = make_rule(db, admin_user, scope=RuleScope.FIRM_WIDE, client_ref="")
    assert rule.status is RuleStatus.PROPOSED
    assert not rule.is_live


def test_a_client_rule_is_active_immediately(db: Session, reviewer_user: User) -> None:
    assert make_rule(db, reviewer_user).status is RuleStatus.ACTIVE


def test_a_proposed_firm_wide_rule_does_not_apply_to_anybody(
    db: Session, admin_user: User
) -> None:
    make_rule(db, admin_user, scope=RuleScope.FIRM_WIDE, client_ref="")
    assert live_rules(db, client_ref=CLIENT) == []


def test_approving_makes_it_live(db: Session, admin_user: User) -> None:
    rule = make_rule(db, admin_user, scope=RuleScope.FIRM_WIDE, client_ref="")
    decide_rule(db, rule, approve=True, actor=admin_user, note="Agreed.")
    db.commit()

    assert rule.status is RuleStatus.ACTIVE
    assert [r.id for r in live_rules(db, client_ref=CLIENT)] == [rule.id]


def test_rejecting_keeps_the_row_and_the_reason(db: Session, admin_user: User) -> None:
    rule = make_rule(db, admin_user, scope=RuleScope.FIRM_WIDE, client_ref="")
    decide_rule(db, rule, approve=False, actor=admin_user, note="Too broad.")
    db.commit()

    assert rule.status is RuleStatus.REJECTED
    assert rule.decision_note == "Too broad."
    assert rule.decided_by_id == admin_user.id


def test_a_decided_rule_cannot_be_decided_again(db: Session, admin_user: User) -> None:
    rule = make_rule(db, admin_user, scope=RuleScope.FIRM_WIDE, client_ref="")
    decide_rule(db, rule, approve=True, actor=admin_user)
    db.commit()

    with pytest.raises(RuleError, match="not awaiting a decision"):
        decide_rule(db, rule, approve=False, actor=admin_user)


def test_a_firm_wide_rule_never_carries_a_client_reference(
    db: Session, admin_user: User
) -> None:
    """A row that reads as scoped but behaves as global is a row waiting to mislead."""
    rule = make_rule(db, admin_user, scope=RuleScope.FIRM_WIDE, client_ref=CLIENT)
    assert rule.client_ref == ""


def test_a_client_rule_without_a_client_is_refused(db: Session, reviewer_user: User) -> None:
    with pytest.raises(RuleError, match="needs a client"):
        create_rule(
            db,
            scope=RuleScope.CLIENT,
            match_text="stripe",
            account_name="Bank charges",
            actor=reviewer_user,
        )


# --- Precedence -----------------------------------------------------------


def test_the_narrowest_scope_wins(db: Session, admin_user: User) -> None:
    """A client who books Stripe fees elsewhere overrides the firm default, not argues."""
    firm = make_rule(
        db, admin_user, scope=RuleScope.FIRM_WIDE, client_ref="",
        account_name="Bank charges",
    )
    decide_rule(db, firm, approve=True, actor=admin_user)
    make_rule(db, admin_user, scope=RuleScope.CLIENT, account_name="Merchant fees")
    work_rule = make_rule(
        db, admin_user, scope=RuleScope.WORK_ITEM, work_item_ref="WI-1",
        client_ref=CLIENT, account_name="Payment processing",
    )
    db.commit()

    rules = live_rules(db, client_ref=CLIENT, work_item_ref="WI-1")
    chosen = resolve(rules, "Stripe monthly fee", "")
    assert chosen.id == work_rule.id
    assert chosen.account_name == "Payment processing"


def test_a_client_rule_does_not_leak_to_another_client(
    db: Session, reviewer_user: User
) -> None:
    make_rule(db, reviewer_user, client_ref="OTHER")
    assert live_rules(db, client_ref=CLIENT) == []


def test_the_newest_rule_wins_within_a_scope(db: Session, reviewer_user: User) -> None:
    """A later correction is a more current view of how the firm wants this booked."""
    make_rule(db, reviewer_user, account_name="Old account")
    newer = make_rule(db, reviewer_user, account_name="New account")

    rules = live_rules(db, client_ref=CLIENT)
    assert resolve(rules, "Stripe fee", "").id == newer.id


def test_matching_is_case_insensitive_substring(db: Session, reviewer_user: User) -> None:
    rule = make_rule(db, reviewer_user, match_text="Stripe")
    assert rule.matches("STRIPE PAYMENTS LTD", "")
    assert rule.matches("monthly stripe fee", "")
    assert not rule.matches("Square fee", "")


def test_a_rule_can_match_on_the_account_name_instead(
    db: Session, reviewer_user: User
) -> None:
    rule = make_rule(
        db, reviewer_user, match_field=MatchField.ACCOUNT_NAME, match_text="sundry"
    )
    assert rule.matches("", "Sundry expenses")
    assert not rule.matches("Sundry something", "Rent")


# --- Versioning -----------------------------------------------------------


def test_editing_supersedes_rather_than_overwrites(db: Session, reviewer_user: User) -> None:
    """The rule as it stood is the answer to what an earlier run did."""
    original = make_rule(db, reviewer_user, account_name="Bank charges")
    replacement = revise_rule(
        db, original, actor=reviewer_user, account_name="Merchant fees"
    )
    db.commit()

    assert original.status is RuleStatus.SUPERSEDED
    assert original.account_name == "Bank charges"  # untouched
    assert replacement.version == 2
    assert replacement.supersedes_id == original.id
    assert replacement.account_name == "Merchant fees"


def test_only_the_current_version_applies(db: Session, reviewer_user: User) -> None:
    original = make_rule(db, reviewer_user, account_name="Bank charges")
    revise_rule(db, original, actor=reviewer_user, account_name="Merchant fees")
    db.commit()

    rules = live_rules(db, client_ref=CLIENT)
    assert len(rules) == 1
    assert rules[0].account_name == "Merchant fees"


def test_revising_a_firm_wide_rule_sends_it_back_for_approval(
    db: Session, admin_user: User
) -> None:
    """An approved rule edited into something else has not been approved."""
    rule = make_rule(db, admin_user, scope=RuleScope.FIRM_WIDE, client_ref="")
    decide_rule(db, rule, approve=True, actor=admin_user)
    db.commit()

    replacement = revise_rule(db, rule, actor=admin_user, account_name="Something else")
    db.commit()
    assert replacement.status is RuleStatus.PROPOSED
    assert live_rules(db, client_ref=CLIENT) == []


def test_history_walks_the_whole_chain(db: Session, reviewer_user: User) -> None:
    first = make_rule(db, reviewer_user, account_name="One")
    second = revise_rule(db, first, actor=reviewer_user, account_name="Two")
    db.commit()
    third = revise_rule(db, second, actor=reviewer_user, account_name="Three")
    db.commit()

    history = version_history(db, third)
    assert [rule.account_name for rule in history] == ["Three", "Two", "One"]


def test_a_superseded_rule_cannot_be_edited(db: Session, reviewer_user: User) -> None:
    original = make_rule(db, reviewer_user)
    revise_rule(db, original, actor=reviewer_user, account_name="Later")
    db.commit()

    with pytest.raises(RuleError, match="cannot be edited"):
        revise_rule(db, original, actor=reviewer_user, account_name="Yet another")


def test_retiring_stops_it_applying_but_keeps_the_row(
    db: Session, reviewer_user: User
) -> None:
    rule = make_rule(db, reviewer_user)
    retire_rule(db, rule, actor=reviewer_user, note="No longer how we book these.")
    db.commit()

    assert rule.status is RuleStatus.RETIRED
    assert live_rules(db, client_ref=CLIENT) == []
    assert db.get(Rule, rule.id) is not None


# --- The prompt -----------------------------------------------------------


def test_rules_are_described_for_the_model(db: Session, reviewer_user: User) -> None:
    make_rule(db, reviewer_user, match_text="stripe", account_name="Bank charges")
    text = describe_for_prompt(live_rules(db, client_ref=CLIENT))

    assert "Firm rules" in text
    assert "stripe" in text
    assert "Bank charges" in text
    assert "override" in text.lower()


def test_no_rules_produces_no_prompt_section() -> None:
    assert describe_for_prompt([]) == ""


# --- Enforcement in the engine --------------------------------------------


def test_a_rule_corrects_the_models_account(
    db: Session, with_documents: WorkItem, reviewer_user: User  # noqa: F811
) -> None:
    """The prompt asks; this enforces. "Usually" is not what a firm means by "always"."""
    make_rule(
        db, reviewer_user, match_text="bank fee", account_name="Merchant fees",
        account_code="6150",
    )
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31", "memo": "Fees", "confidence": 0.9,
                "lines": [
                    {"account_name": "Bank charges", "account_code": "6100",
                     "debit": 240.00, "description": "Monthly bank fee"},
                    {"account_name": "Bank", "account_code": "1000", "credit": 240.00},
                ],
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))

    entry = db.scalars(select(JournalEntry)).one()
    corrected = next(line for line in entry.lines if line.debit > 0)
    assert corrected.account_name == "Merchant fees"
    assert corrected.account_code == "6150"


def test_the_correction_is_recorded_not_silent(
    db: Session, with_documents: WorkItem, reviewer_user: User  # noqa: F811
) -> None:
    """An unexplained account change is worse than no rule at all."""
    rule = make_rule(
        db, reviewer_user, match_text="bank fee", account_name="Merchant fees"
    )
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31", "memo": "Fees", "confidence": 0.9,
                "lines": [
                    {"account_name": "Bank charges", "debit": 240.00,
                     "description": "Monthly bank fee"},
                    {"account_name": "Bank", "credit": 240.00},
                ],
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))

    decision = db.scalars(
        select(AIDecision).where(AIDecision.subject.like("Rule applied%"))
    ).one()
    assert decision.origin is DecisionOrigin.HUMAN_CORRECTED
    assert f"rule #{rule.id}" in decision.basis
    assert "Bank charges" in decision.decision  # names what it replaced
    assert db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.RULE_APPLIED)
    ).all()


def test_a_rule_the_model_already_followed_changes_nothing(
    db: Session, with_documents: WorkItem, reviewer_user: User  # noqa: F811
) -> None:
    make_rule(db, reviewer_user, match_text="bank fee", account_name="Bank charges",
              account_code="6100")
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31", "memo": "Fees", "confidence": 0.9,
                "lines": [
                    {"account_name": "Bank charges", "account_code": "6100",
                     "debit": 240.00, "description": "Monthly bank fee"},
                    {"account_name": "Bank", "account_code": "1000", "credit": 240.00},
                ],
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))

    assert not db.scalars(
        select(AIDecision).where(AIDecision.subject.like("Rule applied%"))
    ).all()


def test_applying_a_rule_counts_it(
    db: Session, with_documents: WorkItem, reviewer_user: User  # noqa: F811
) -> None:
    """A rule that never fires is either wrong or obsolete. Both are worth seeing."""
    rule = make_rule(db, reviewer_user, match_text="bank fee", account_name="Merchant fees")
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31", "memo": "Fees", "confidence": 0.9,
                "lines": [
                    {"account_name": "Bank charges", "debit": 240.00,
                     "description": "Monthly bank fee"},
                    {"account_name": "Bank", "credit": 240.00},
                ],
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))

    db.refresh(rule)
    assert rule.times_applied == 1
    assert rule.last_applied_at is not None


def test_the_rules_reach_the_prompt(
    db: Session, with_documents: WorkItem, reviewer_user: User  # noqa: F811
) -> None:
    make_rule(db, reviewer_user, match_text="stripe", account_name="Merchant fees")
    model = StubModel()
    start_run(db, with_documents, model=model)

    assert "Firm rules" in model.prompts[0]
    assert "stripe" in model.prompts[0]


# --- API ------------------------------------------------------------------


def test_rules_endpoints_require_a_session(client: TestClient) -> None:
    assert client.get("/api/rules").status_code == 401


def test_staff_cannot_create_a_rule(staff_client: TestClient) -> None:
    response = staff_client.post(
        "/api/rules",
        json={"scope": "client", "match_text": "stripe", "account_name": "Bank charges",
              "client_ref": "ACME"},
    )
    assert response.status_code == 403


def test_a_reviewer_cannot_approve_a_firm_wide_rule(
    client: TestClient, db: Session, reviewer_user: User
) -> None:
    """Spec item 11: firm-wide rules require an admin."""
    from tests.conftest import STAFF_PASSWORD, login

    rule = make_rule(db, reviewer_user, scope=RuleScope.FIRM_WIDE, client_ref="")
    login(client, reviewer_user.email, STAFF_PASSWORD)

    response = client.post(f"/api/rules/{rule.id}/decision", json={"approve": True})
    assert response.status_code == 403


def test_create_revise_and_approve_through_the_api(
    admin_client: TestClient, db: Session
) -> None:
    created = admin_client.post(
        "/api/rules",
        json={
            "scope": "firm_wide",
            "match_text": "stripe",
            "account_name": "Bank charges",
            "account_code": "6100",
            "note": "Payment processor fees.",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "proposed"
    rule_id = created.json()["id"]

    revised = admin_client.post(
        f"/api/rules/{rule_id}/revise", json={"account_name": "Merchant fees"}
    )
    assert revised.status_code == 200
    assert revised.json()["version"] == 2
    assert revised.json()["supersedes_id"] == rule_id

    approved = admin_client.post(
        f"/api/rules/{revised.json()['id']}/decision",
        json={"approve": True, "note": "Fine."},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "active"


def test_the_list_hides_superseded_versions_by_default(
    admin_client: TestClient, db: Session, reviewer_user: User
) -> None:
    original = make_rule(db, reviewer_user)
    revise_rule(db, original, actor=reviewer_user, account_name="Later")
    db.commit()

    default = admin_client.get("/api/rules").json()
    assert len(default) == 1
    assert len(admin_client.get("/api/rules?include_superseded=true").json()) == 2


def test_rules_are_searchable(
    admin_client: TestClient, db: Session, reviewer_user: User
) -> None:
    make_rule(db, reviewer_user, match_text="stripe", account_name="Bank charges")
    make_rule(db, reviewer_user, match_text="rent", account_name="Premises")

    found = admin_client.get("/api/rules?search=stripe").json()
    assert len(found) == 1
    assert found[0]["match_text"] == "stripe"


def test_history_is_available_through_the_api(
    admin_client: TestClient, db: Session, reviewer_user: User
) -> None:
    original = make_rule(db, reviewer_user, account_name="One")
    replacement = revise_rule(db, original, actor=reviewer_user, account_name="Two")
    db.commit()

    history = admin_client.get(f"/api/rules/{replacement.id}/history").json()
    assert [item["account_name"] for item in history] == ["Two", "One"]


def test_the_applicable_endpoint_shows_precedence(
    admin_client: TestClient, db: Session, admin_user: User
) -> None:
    firm = make_rule(db, admin_user, scope=RuleScope.FIRM_WIDE, client_ref="")
    decide_rule(db, firm, approve=True, actor=admin_user)
    make_rule(db, admin_user, scope=RuleScope.CLIENT, account_name="Merchant fees")
    db.commit()

    applicable = admin_client.get(f"/api/rules/applicable?client_ref={CLIENT}").json()
    assert [item["scope"] for item in applicable] == ["client", "firm_wide"]


# --- Learning from a correction -------------------------------------------


def test_resolving_a_flag_can_save_a_rule(
    admin_client: TestClient, db: Session, work_item: WorkItem  # noqa: F811
) -> None:
    """Spec safeguard 6, in one request — a separate step is a step people skip."""
    # No baseline, so the run raises a flag for a reviewer to resolve.
    outcome = start_run(db, work_item, model=StubModel())
    flag = outcome.run.flags[0]

    response = admin_client.post(
        f"/api/flags/{flag.id}/resolve",
        json={
            "resolution": "Booked to merchant fees by hand.",
            "learn": {
                "scope": "client",
                "match_text": "stripe",
                "account_name": "Merchant fees",
            },
        },
    )
    assert response.status_code == 200

    rule = db.scalars(select(Rule)).one()
    assert rule.scope is RuleScope.CLIENT
    assert rule.client_ref == CLIENT
    assert rule.source_flag_id == flag.id
    assert rule.source_run_id == outcome.run.id


def test_reviewing_an_entry_can_save_a_rule(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    start_run(db, with_documents, model=StubModel())
    entry = db.scalars(select(JournalEntry)).one()

    response = admin_client.post(
        f"/api/journal-entries/{entry.id}/review",
        json={
            "approve": True,
            "learn": {
                "scope": "firm_wide",
                "match_text": "bank fee",
                "account_name": "Bank charges",
            },
        },
    )
    assert response.status_code == 200

    rule = db.scalars(select(Rule)).one()
    assert rule.status is RuleStatus.PROPOSED  # firm-wide still needs an admin
    assert rule.source_entry_id == entry.id


def test_a_correction_without_a_rule_saves_nothing(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    start_run(db, with_documents, model=StubModel())
    entry = db.scalars(select(JournalEntry)).one()

    admin_client.post(f"/api/journal-entries/{entry.id}/review", json={"approve": True})
    assert db.scalars(select(Rule)).all() == []
