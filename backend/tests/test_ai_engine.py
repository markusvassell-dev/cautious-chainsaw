"""The AI bookkeeping engine (Phase 4).

The model is stubbed. That is the point: these tests are not about whether Claude does
good bookkeeping, they are about whether this system handles what comes back — including
when what comes back is wrong, malformed, or hostile to the schema.

The engine's job is to trust the model with bookkeeping and trust nothing about the shape
of its output, so most of what follows feeds it bad data and checks that a run still
finishes with the good parts recorded and the bad parts flagged.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.engine import RunBlocked, start_run
from app.ai.provider import AIError, ModelResult
from app.models.audit import AuditAction, AuditEvent
from app.models.client import Client, ReviewMode
from app.models.client_request import ClientRequest
from app.models.document import Document, DocumentKind, DocumentSource
from app.models.run import (
    AIDecision,
    BookkeepingRun,
    DecisionOrigin,
    FlagKind,
    FlagStatus,
    JournalEntry,
    ReviewFlag,
    ReviewStatus,
    RunStatus,
)
from app.models.work_item import WorkItem
from tests.test_extraction import make_xlsx
from tests.test_prior_year import make_document, make_package

CLIENT = "ACME"


class StubModel:
    """Returns whatever the test wants, and records what it was asked."""

    def __init__(
        self,
        payload: dict[str, Any] | None = None,
        *,
        configured: bool = True,
        warnings: list[str] | None = None,
        raises: Exception | None = None,
    ) -> None:
        self._payload = payload if payload is not None else minimal_payload()
        self._configured = configured
        self._warnings = warnings or []
        self._raises = raises
        self.prompts: list[str] = []
        self.systems: list[str] = []

    @property
    def configured(self) -> bool:
        return self._configured

    @property
    def model_name(self) -> str:
        return "stub-model"

    def complete(self, *, system: str, prompt: str, schema: dict) -> ModelResult:
        if self._raises:
            raise self._raises
        self.systems.append(system)
        self.prompts.append(prompt)
        return ModelResult(
            payload=self._payload, model="stub-model", warnings=list(self._warnings)
        )


def minimal_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "summary": "Prepared the year's bookkeeping from the bank statements.",
        "journal_entries": [
            {
                "entry_date": "2025-03-31",
                "memo": "Bank charges for the year",
                "source_document": "bank.csv",
                "confidence": 0.95,
                "lines": [
                    {"account_name": "Bank charges", "account_code": "6100", "debit": 240.00},
                    {"account_name": "Bank", "account_code": "1000", "credit": 240.00},
                ],
            }
        ],
        "decisions": [
            {
                "subject": "Bank charges",
                "decision": "Booked to 6100 Bank charges, as in the prior year.",
                "reasoning": "Same monthly fee, same counterparty.",
                "basis": "prior year: 2024 workpapers, account 6100",
                "source_document": "bank.csv",
                "confidence": 0.95,
            }
        ],
        "flags": [],
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def work_item(db: Session) -> WorkItem:
    item = WorkItem(
        karbon_key="WI-1",
        title="2025 Client Bookkeeping",
        client_ref=CLIENT,
        client_name="Acme Holdings",
        in_scope=True,
    )
    db.add(item)
    db.add(Client(client_ref=CLIENT, name="Acme Holdings"))
    db.commit()
    db.refresh(item)
    return item


@pytest.fixture
def with_documents(db: Session, work_item: WorkItem) -> WorkItem:
    """A current-year source document and a prior-year baseline that can be read."""
    current = make_document(
        db, "bank.csv", b"Date,Description,Amount\n2025-03-31,Bank fee,-240.00\n", "text/csv"
    )
    current.work_item_ref = work_item.karbon_key

    package = make_package(db, label="2024 Bookkeeping")
    prior = make_document(
        db,
        "2024-workpapers.xlsx",
        make_xlsx([["Account", "Code", "Balance"], ["Bank charges", "6100", 235.0]]),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    from app.services.prior_year import add_document

    add_document(db, package, prior)
    db.commit()
    return work_item


# --- The happy path -------------------------------------------------------


def test_a_clean_run_records_entries_decisions_and_finishes_ready(
    db: Session, with_documents: WorkItem
) -> None:
    outcome = start_run(db, with_documents, model=StubModel())

    assert outcome.run.status is RunStatus.READY
    assert outcome.entries == 1
    assert outcome.decisions == 1
    assert outcome.blocking_flags == 0

    entry = db.scalars(select(JournalEntry)).one()
    assert entry.balances
    assert entry.total_debit == Decimal("240.00")
    assert entry.lines[0].account_code == "6100"


def test_the_prompt_contains_both_prior_and_current_documents(
    db: Session, with_documents: WorkItem
) -> None:
    model = StubModel()
    start_run(db, with_documents, model=model)

    prompt = model.prompts[0]
    assert "bank.csv" in prompt
    assert "2024-workpapers.xlsx" in prompt
    assert "Prior-year documents" in prompt
    assert "Current-year documents" in prompt


def test_the_system_prompt_forbids_matching_prior_year_amounts(
    db: Session, with_documents: WorkItem
) -> None:
    """Spec item 9. The naive reading of "compare to last year" would manufacture agreement."""
    model = StubModel()
    start_run(db, with_documents, model=model)
    system = model.systems[0]

    assert "DO NOT make current-year amounts match the prior year" in system
    assert "DO NOT reach tax conclusions" in system


def test_a_decision_records_its_evidence(db: Session, with_documents: WorkItem) -> None:
    """Spec safeguard 2, field for field."""
    start_run(db, with_documents, model=StubModel())
    decision = db.scalars(select(AIDecision)).one()

    assert decision.source_document_id is not None  # resolved to a real row
    assert decision.source_document_name == "bank.csv"
    assert decision.basis.startswith("prior year:")
    assert decision.reasoning
    assert decision.confidence == Decimal("0.950")
    assert decision.origin is DecisionOrigin.AUTOMATIC


def test_the_run_records_which_baseline_it_used_and_why(
    db: Session, with_documents: WorkItem
) -> None:
    outcome = start_run(db, with_documents, model=StubModel())
    assert outcome.run.prior_year_package_id is not None
    assert outcome.run.baseline_reason
    assert outcome.run.prior_year_documents == 1


# --- Checking the model's work --------------------------------------------


def test_an_unbalanced_entry_is_flagged_and_still_recorded(
    db: Session, with_documents: WorkItem
) -> None:
    """Spec item 10: keep the work, flag the problem. Losing the entry helps nobody."""
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31",
                "memo": "Lopsided",
                "confidence": 0.9,
                "lines": [
                    {"account_name": "Bank charges", "debit": 240.00},
                    {"account_name": "Bank", "credit": 200.00},
                ],
            }
        ]
    )
    outcome = start_run(db, with_documents, model=StubModel(payload))

    entry = db.scalars(select(JournalEntry)).one()
    assert not entry.balances
    flags = db.scalars(
        select(ReviewFlag).where(ReviewFlag.kind == FlagKind.UNBALANCED_ENTRY)
    ).all()
    assert len(flags) == 1
    assert flags[0].is_blocking
    assert outcome.run.status is RunStatus.NEEDS_REVIEW


def test_balance_is_recomputed_not_believed(db: Session, with_documents: WorkItem) -> None:
    """A model claiming an entry balances does not make it balance."""
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31",
                "memo": "Claims to balance",
                "confidence": 1.0,
                "balances": True,  # the model says so; the engine checks anyway
                "lines": [
                    {"account_name": "A", "debit": 100.00},
                    {"account_name": "B", "credit": 50.00},
                ],
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))
    assert db.scalars(
        select(ReviewFlag).where(ReviewFlag.kind == FlagKind.UNBALANCED_ENTRY)
    ).all()


def test_low_confidence_entries_are_flagged_against_the_threshold(
    db: Session, with_documents: WorkItem
) -> None:
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31",
                "memo": "A guess",
                "confidence": 0.3,
                "lines": [
                    {"account_name": "A", "debit": 100.00},
                    {"account_name": "B", "credit": 100.00},
                ],
            }
        ]
    )
    outcome = start_run(db, with_documents, model=StubModel(payload))

    flags = db.scalars(
        select(ReviewFlag).where(ReviewFlag.kind == FlagKind.LOW_CONFIDENCE)
    ).all()
    assert flags and flags[0].is_blocking
    assert outcome.run.status is RunStatus.NEEDS_REVIEW


def test_a_per_client_threshold_overrides_the_firm_default(
    db: Session, with_documents: WorkItem
) -> None:
    client = db.scalar(select(Client).where(Client.client_ref == CLIENT))
    client.confidence_threshold = 0.99
    db.commit()

    # 0.95 clears the firm default of 0.75 but not this client's 0.99.
    outcome = start_run(db, with_documents, model=StubModel())
    assert outcome.run.confidence_threshold == Decimal("0.990")
    assert db.scalars(
        select(ReviewFlag).where(ReviewFlag.kind == FlagKind.LOW_CONFIDENCE)
    ).all()


def test_confidence_out_of_range_is_clamped(db: Session, with_documents: WorkItem) -> None:
    """A model reporting 1.4 is reporting nothing useful."""
    payload = minimal_payload(
        decisions=[{"subject": "X", "decision": "Y", "confidence": 1.4}]
    )
    start_run(db, with_documents, model=StubModel(payload))
    assert db.scalars(select(AIDecision)).first().confidence == Decimal("1.000")


def test_money_survives_as_decimal_not_float(db: Session, with_documents: WorkItem) -> None:
    """Entries that must balance cannot be stored in a type that does not add up."""
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31",
                "memo": "Thirds",
                "confidence": 0.9,
                "lines": [
                    {"account_name": "A", "debit": "0.10"},
                    {"account_name": "B", "debit": "0.20"},
                    {"account_name": "C", "credit": "0.30"},
                ],
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))
    entry = db.scalars(select(JournalEntry)).one()
    assert entry.balances  # 0.10 + 0.20 == 0.30 exactly, in Decimal


def test_amounts_with_currency_symbols_and_commas_are_parsed(
    db: Session, with_documents: WorkItem
) -> None:
    payload = minimal_payload(
        journal_entries=[
            {
                "entry_date": "2025-03-31",
                "memo": "Formatted",
                "confidence": 0.9,
                "lines": [
                    {"account_name": "A", "debit": "$1,240.50"},
                    {"account_name": "B", "credit": "1240.50"},
                ],
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))
    entry = db.scalars(select(JournalEntry)).one()
    assert entry.total_debit == Decimal("1240.50")
    assert entry.balances


# --- Malformed output -----------------------------------------------------


def test_garbage_in_the_entry_list_does_not_lose_the_good_entries(
    db: Session, with_documents: WorkItem
) -> None:
    payload = minimal_payload(
        journal_entries=[
            "not an object",
            {"entry_date": "2025-01-01", "confidence": 0.9, "lines": []},  # no lines
            {
                "entry_date": "2025-03-31",
                "memo": "Good",
                "confidence": 0.9,
                "lines": [
                    {"account_name": "A", "debit": 10},
                    {"account_name": "B", "credit": 10},
                ],
            },
        ]
    )
    outcome = start_run(db, with_documents, model=StubModel(payload))
    assert outcome.entries == 1
    assert db.scalars(select(JournalEntry)).one().memo == "Good"


def test_a_missing_entries_key_still_produces_a_run(
    db: Session, with_documents: WorkItem
) -> None:
    outcome = start_run(db, with_documents, model=StubModel({"summary": "Nothing to do."}))
    assert outcome.run.status in {RunStatus.READY, RunStatus.NEEDS_REVIEW}
    assert outcome.entries == 0


def test_an_unrecognised_flag_kind_becomes_uncertain_rather_than_being_dropped(
    db: Session, with_documents: WorkItem
) -> None:
    payload = minimal_payload(
        flags=[{"kind": "something_new", "title": "Odd", "detail": "Unclear"}]
    )
    start_run(db, with_documents, model=StubModel(payload))
    flag = db.scalars(select(ReviewFlag).where(ReviewFlag.title == "Odd")).one()
    assert flag.kind is FlagKind.UNCERTAIN_ENTRY


def test_a_citation_that_matches_nothing_keeps_the_text_without_inventing_a_link(
    db: Session, with_documents: WorkItem
) -> None:
    payload = minimal_payload(
        decisions=[
            {
                "subject": "Rent",
                "decision": "Booked to 6200",
                "source_document": "a-file-that-does-not-exist.pdf",
                "confidence": 0.9,
            }
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))
    decision = db.scalars(select(AIDecision)).one()
    assert decision.source_document_id is None
    assert decision.source_document_name == "a-file-that-does-not-exist.pdf"


# --- Facts the engine knows independently ---------------------------------


def test_an_unreadable_document_is_flagged_even_when_the_model_says_nothing(
    db: Session, work_item: WorkItem
) -> None:
    """"The model didn't notice" is not a reason a reviewer never hears about a scan."""
    scan = make_document(db, "receipt.jpg", b"\xff\xd8\xff\xe0 jpeg", "image/jpeg")
    scan.work_item_ref = work_item.karbon_key
    make_package(db, label="2024")
    db.commit()

    outcome = start_run(db, work_item, model=StubModel())

    flags = db.scalars(
        select(ReviewFlag).where(ReviewFlag.kind == FlagKind.UNREADABLE_FILE)
    ).all()
    assert len(flags) == 1
    assert flags[0].source_document_name == "receipt.jpg"
    assert outcome.run.documents_unreadable == 1
    assert outcome.run.status is RunStatus.NEEDS_REVIEW


def test_a_document_in_both_years_is_flagged_once_not_twice(
    db: Session, work_item: WorkItem
) -> None:
    """A prior-year schedule re-attached to this year's work item is still one file.

    Flagging per appearance rather than per document would make a reviewer resolve the
    same problem twice to clear it.
    """
    scan = make_document(db, "receipt.jpg", b"\xff\xd8\xff\xe0 jpeg", "image/jpeg")
    scan.work_item_ref = work_item.karbon_key
    package = make_package(db, label="2024")
    from app.services.prior_year import add_document

    add_document(db, package, scan)
    db.commit()

    outcome = start_run(db, work_item, model=StubModel())

    unreadable = db.scalars(
        select(ReviewFlag).where(ReviewFlag.kind == FlagKind.UNREADABLE_FILE)
    ).all()
    assert len(unreadable) == 1
    assert outcome.run.documents_unreadable == 1


def test_no_prior_year_baseline_is_a_blocking_flag(db: Session, work_item: WorkItem) -> None:
    outcome = start_run(db, work_item, model=StubModel())

    flags = db.scalars(
        select(ReviewFlag).where(ReviewFlag.kind == FlagKind.MISSING_DOCUMENT)
    ).all()
    assert any("prior-year baseline" in flag.title.lower() for flag in flags)
    assert outcome.run.status is RunStatus.NEEDS_REVIEW


def test_a_truncated_model_response_is_flagged(db: Session, with_documents: WorkItem) -> None:
    """A cut-short analysis must not be treated as a complete one."""
    model = StubModel(warnings=["The model hit its output limit."])
    outcome = start_run(db, with_documents, model=model)
    assert outcome.run.status is RunStatus.NEEDS_REVIEW
    assert any("incomplete" in flag.title.lower() for flag in outcome.run.flags)


# --- Review mode ----------------------------------------------------------


def test_human_review_required_holds_even_a_clean_run(
    db: Session, with_documents: WorkItem
) -> None:
    client = db.scalar(select(Client).where(Client.client_ref == CLIENT))
    client.review_mode = ReviewMode.HUMAN_REVIEW_REQUIRED
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    assert outcome.run.status is RunStatus.NEEDS_REVIEW


def test_auto_upload_still_holds_a_run_with_blocking_flags(
    db: Session, with_documents: WorkItem
) -> None:
    """Auto-upload is a statement about clean runs, not permission to upload known problems."""
    client = db.scalar(select(Client).where(Client.client_ref == CLIENT))
    client.review_mode = ReviewMode.AUTO_UPLOAD
    db.commit()

    payload = minimal_payload(
        flags=[
            {
                "kind": "unknown_account",
                "title": "Unknown account",
                "detail": "No prior-year equivalent",
                "is_blocking": True,
            }
        ]
    )
    outcome = start_run(db, with_documents, model=StubModel(payload))
    assert outcome.run.status is RunStatus.NEEDS_REVIEW


def test_a_work_item_review_mode_beats_the_client_setting(
    db: Session, with_documents: WorkItem
) -> None:
    client = db.scalar(select(Client).where(Client.client_ref == CLIENT))
    client.review_mode = ReviewMode.HUMAN_REVIEW_REQUIRED
    with_documents.review_mode = ReviewMode.AUTO_UPLOAD
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    assert outcome.run.status is RunStatus.READY


def test_paused_automation_blocks_the_run(db: Session, with_documents: WorkItem) -> None:
    client = db.scalar(select(Client).where(Client.client_ref == CLIENT))
    client.automation_paused = True
    client.pause_reason = "Engagement under review."
    db.commit()

    with pytest.raises(RunBlocked, match="paused"):
        start_run(db, with_documents, model=StubModel())


def test_an_unconfigured_model_blocks_rather_than_failing_mysteriously(
    db: Session, with_documents: WorkItem
) -> None:
    with pytest.raises(RunBlocked, match="ANTHROPIC_API_KEY"):
        start_run(db, with_documents, model=StubModel(configured=False))


# --- Failure ---------------------------------------------------------------


def test_a_model_failure_leaves_a_failed_run_not_a_missing_one(
    db: Session, with_documents: WorkItem
) -> None:
    with pytest.raises(AIError):
        start_run(db, with_documents, model=StubModel(raises=AIError("upstream exploded")))

    run = db.scalars(select(BookkeepingRun)).one()
    assert run.status is RunStatus.FAILED
    assert "exploded" in run.error
    assert run.finished_at is not None


# --- Missing information --------------------------------------------------


def test_missing_information_opens_a_staff_request_and_emails_nobody(
    db: Session, with_documents: WorkItem
) -> None:
    """The client-facing path always runs through a person (spec item 14)."""
    payload = minimal_payload(
        missing_information=[
            {"description": "March bank statement", "period": "2025-03"},
            {"description": "Receipt for cheque 1042"},
        ]
    )
    start_run(db, with_documents, model=StubModel(payload))

    request = db.scalars(select(ClientRequest)).one()
    assert len(request.missing_items) == 2
    assert request.status.value == "draft"  # queued, not sent
    # The draft is addressed to the client but has not been delivered to anyone.
    assert request.delivered_via in ([], None)


def test_a_queued_request_carries_its_draft_immediately(
    db: Session, with_documents: WorkItem
) -> None:
    """A staff member reviewing the queue must be able to read what it says.

    Composing the message only at dispatch left engine-created requests sitting in the
    dashboard with an empty body until the quiet period elapsed.
    """
    payload = minimal_payload(
        missing_information=[{"description": "March bank statement", "period": "2025-03"}]
    )
    start_run(db, with_documents, model=StubModel(payload))

    request = db.scalars(select(ClientRequest)).one()
    assert request.draft_subject
    assert "March bank statement" in request.draft_body


def test_adding_an_item_to_a_queued_request_updates_its_draft(
    db: Session, with_documents: WorkItem
) -> None:
    """The draft is a function of the item list, so it has to follow the list."""
    start_run(
        db,
        with_documents,
        model=StubModel(minimal_payload(missing_information=[{"description": "First item"}])),
    )
    start_run(
        db,
        with_documents,
        model=StubModel(minimal_payload(missing_information=[{"description": "Second item"}])),
    )

    request = db.scalars(select(ClientRequest)).one()  # batched, not duplicated
    assert "First item" in request.draft_body
    assert "Second item" in request.draft_body


def test_the_client_facing_draft_carries_no_internal_detail(
    db: Session, with_documents: WorkItem
) -> None:
    payload = minimal_payload(
        missing_information=[{"description": "March bank statement", "period": "2025-03"}]
    )
    start_run(db, with_documents, model=StubModel(payload))

    body = db.scalars(select(ClientRequest)).one().draft_body.lower()
    for internal in ("confidence", "journal entry", "flag", "ai ", "model"):
        assert internal not in body


# --- Validation and audit -------------------------------------------------


def test_the_validation_gate_reports_every_check_not_only_failures(
    db: Session, with_documents: WorkItem
) -> None:
    outcome = start_run(db, with_documents, model=StubModel())
    checks = outcome.run.validation["checks"]

    # The gate covers every condition core workflow item 6 names.
    names = {check["check"] for check in checks}
    assert "Journal entries balance" in names
    assert "Required documents are present" in names
    assert "All required files were readable" in names
    assert "No blocking unknown items remain" in names
    assert "No unresolved human flags" in names
    assert "Treatment is explainable from the prior year" in names
    assert all("passed" in check and "detail" in check for check in checks)
    assert outcome.run.validation["passed"] is True


def test_a_run_writes_start_and_completion_audit_events(
    db: Session, with_documents: WorkItem
) -> None:
    start_run(db, with_documents, model=StubModel())
    actions = {event.action for event in db.scalars(select(AuditEvent))}

    assert AuditAction.AI_RUN_STARTED in actions
    assert AuditAction.AI_RUN_COMPLETED in actions
    assert AuditAction.JOURNAL_ENTRY_CREATED in actions
    assert AuditAction.AI_DECISION_RECORDED in actions


def test_audit_detail_carries_no_client_financial_data(
    db: Session, with_documents: WorkItem
) -> None:
    """Spec item 9: do not log sensitive client data unnecessarily."""
    start_run(db, with_documents, model=StubModel())
    for event in db.scalars(select(AuditEvent)):
        blob = str(event.detail)
        assert "240.00" not in blob
        assert "Bank charges" not in blob


# --- API ------------------------------------------------------------------


def test_runs_are_listed_and_readable_by_staff(
    staff_client: TestClient, db: Session, with_documents: WorkItem
) -> None:
    start_run(db, with_documents, model=StubModel())

    body = staff_client.get("/api/runs").json()
    assert len(body) == 1
    assert body[0]["entry_count"] == 1
    assert body[0]["baseline_reason"]


def test_approving_a_run_with_open_blocking_flags_is_refused(
    admin_client: TestClient, db: Session, work_item: WorkItem
) -> None:
    """An approve button that overrides a blocking flag makes the flag decorative."""
    outcome = start_run(db, work_item, model=StubModel())  # no baseline → blocking flag

    response = admin_client.post(
        f"/api/runs/{outcome.run.id}/decision", json={"approve": True}
    )
    assert response.status_code == 409
    assert "blocking flag" in response.json()["detail"]


def test_resolving_the_flags_then_approving_works(
    admin_client: TestClient, db: Session, work_item: WorkItem
) -> None:
    outcome = start_run(db, work_item, model=StubModel())

    for flag in db.scalars(select(ReviewFlag).where(ReviewFlag.run_id == outcome.run.id)):
        resolved = admin_client.post(
            f"/api/flags/{flag.id}/resolve",
            json={"resolution": "Baseline uploaded by hand."},
        )
        assert resolved.status_code == 200

    response = admin_client.post(
        f"/api/runs/{outcome.run.id}/decision", json={"approve": True, "note": "Checked."}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["approved_by_email"] == "admin@example.com"


def test_a_dismissed_flag_records_who_dismissed_it_and_why(
    admin_client: TestClient, db: Session, work_item: WorkItem
) -> None:
    outcome = start_run(db, work_item, model=StubModel())
    flag = db.scalars(select(ReviewFlag).where(ReviewFlag.run_id == outcome.run.id)).first()

    body = admin_client.post(
        f"/api/flags/{flag.id}/resolve",
        json={"resolution": "Not applicable this year.", "dismiss": True},
    ).json()

    assert body["status"] == "dismissed"
    assert body["resolved_by_email"] == "admin@example.com"
    assert body["resolution"] == "Not applicable this year."


def test_approving_an_entry_marks_its_decisions_human_approved(
    admin_client: TestClient, db: Session, with_documents: WorkItem
) -> None:
    """Leaving `origin` at "automatic" after a human signed off makes the trail wrong."""
    start_run(db, with_documents, model=StubModel())
    entry = db.scalars(select(JournalEntry)).one()

    response = admin_client.post(
        f"/api/journal-entries/{entry.id}/review", json={"approve": True, "note": "Agreed."}
    )
    assert response.status_code == 200
    assert response.json()["review_status"] == "approved"

    db.expire_all()
    decision = db.scalars(select(AIDecision)).one()
    assert decision.origin is DecisionOrigin.HUMAN_APPROVED
    assert decision.reviewed_at is not None


def test_staff_cannot_approve_a_run(
    staff_client: TestClient, db: Session, with_documents: WorkItem
) -> None:
    outcome = start_run(db, with_documents, model=StubModel())
    response = staff_client.post(
        f"/api/runs/{outcome.run.id}/decision", json={"approve": True}
    )
    assert response.status_code == 403


def test_run_endpoints_require_a_session(client: TestClient) -> None:
    assert client.get("/api/runs").status_code == 401
    assert client.get("/api/flags").status_code == 401
    assert client.get("/api/journal-entries").status_code == 401


def test_a_run_cannot_be_started_without_the_ai_configured(
    admin_client: TestClient, db: Session, with_documents: WorkItem
) -> None:
    """The test environment has no API key, so the real code path is exercised here."""
    response = admin_client.post("/api/runs", json={"work_item_id": with_documents.id})
    assert response.status_code == 409
    assert "ANTHROPIC_API_KEY" in response.json()["detail"]


def test_flags_are_never_exposed_on_any_client_facing_payload(
    admin_client: TestClient, db: Session, work_item: WorkItem
) -> None:
    """Spec item 14: human flags go only to the internal team."""
    outcome = start_run(db, work_item, model=StubModel())
    flag_titles = [flag.title for flag in outcome.run.flags]
    assert flag_titles

    for request in db.scalars(select(ClientRequest)):
        for title in flag_titles:
            assert title not in request.draft_body
            assert title not in request.draft_subject


# --- Documents ------------------------------------------------------------


def test_generated_outputs_are_not_fed_back_in_as_source(
    db: Session, with_documents: WorkItem
) -> None:
    """A run's own output must not become the next run's input."""
    output = Document(
        sha256="0" * 64,
        storage_key="generated/out.xlsx",
        filename="completed-package.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes=10,
        source=DocumentSource.GENERATED,
        kind=DocumentKind.GENERATED_OUTPUT,
        client_ref=CLIENT,
        work_item_ref=with_documents.karbon_key,
    )
    db.add(output)
    db.commit()

    model = StubModel()
    start_run(db, with_documents, model=model)
    assert "completed-package.xlsx" not in model.prompts[0]


def test_a_deleted_document_is_not_read(db: Session, with_documents: WorkItem) -> None:
    document = db.scalars(
        select(Document).where(Document.filename == "bank.csv")
    ).one()
    document.is_deleted = True
    db.commit()

    model = StubModel()
    outcome = start_run(db, with_documents, model=model)
    assert "bank.csv" not in model.prompts[0]
    assert outcome.run.documents_considered == 0


# --- Journal entry review status ------------------------------------------


def test_entries_start_pending_review(db: Session, with_documents: WorkItem) -> None:
    start_run(db, with_documents, model=StubModel())
    assert db.scalars(select(JournalEntry)).one().review_status is ReviewStatus.PENDING


def test_open_flags_are_the_default_listing(
    admin_client: TestClient, db: Session, work_item: WorkItem
) -> None:
    outcome = start_run(db, work_item, model=StubModel())
    flag = db.scalars(select(ReviewFlag).where(ReviewFlag.run_id == outcome.run.id)).first()
    flag.status = FlagStatus.RESOLVED
    db.commit()

    open_flags = admin_client.get("/api/flags").json()
    assert all(item["status"] == "open" for item in open_flags)
    assert len(admin_client.get("/api/flags?open_only=false").json()) > len(open_flags)
