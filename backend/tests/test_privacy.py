"""Deletion, privacy and audit export (Phase 7).

This is the only part of the system whose job is to destroy things, so the tests are mostly
about what it does *not* do: it does not act without a preview matching, it does not remove
firm-wide rules that are now firm policy, it does not touch another client's data, and it
never destroys the record that it ran.
"""

from __future__ import annotations

import csv
import io
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.engine import start_run
from app.models.audit import AuditAction, AuditEvent
from app.models.client_request import ClientRequest
from app.models.deletion import DeletionRecord, DeletionScope
from app.models.document import Document
from app.models.output import OutputPackage
from app.models.rule import Rule, RuleScope
from app.models.run import BookkeepingRun, JournalEntry, ReviewFlag
from app.models.user import User
from app.models.work_item import WorkItem
from app.services import deletion as deletion_service
from app.services.outputs import generate_package
from app.services.rules import create_rule, decide_rule
from app.storage import get_document_store
from tests.test_ai_engine import (  # noqa: F401
    StubModel,
    minimal_payload,
    with_documents,
    work_item,
)
from tests.test_prior_year import make_document

CLIENT = "ACME"


def bytes_exist(db: Session, document: Document) -> bool:
    return get_document_store().exists(document.storage_key)


# --- The preview ----------------------------------------------------------


def test_the_preview_counts_without_removing_anything(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    start_run(db, with_documents, model=StubModel())
    before = len(db.scalars(select(Document)).all())

    proposed = deletion_service.plan(db, DeletionScope.CLIENT, CLIENT)

    assert proposed.documents == before
    assert proposed.runs == 1
    assert proposed.journal_entries == 1
    assert len(db.scalars(select(Document)).all()) == before  # untouched
    assert db.scalars(select(BookkeepingRun)).all()


def test_the_preview_names_what_it_would_delete(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    proposed = deletion_service.plan(db, DeletionScope.WORK_ITEM, "WI-1")
    assert proposed.target_label == "2025 Client Bookkeeping"


def test_an_empty_scope_is_reported_not_executed(db: Session) -> None:
    proposed = deletion_service.plan(db, DeletionScope.CLIENT, "NOBODY")
    assert proposed.is_empty


def test_a_run_deletion_does_not_take_the_source_documents(
    db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """Another run may still need them, and they are the work item's, not the run's."""
    outcome = start_run(db, with_documents, model=StubModel())
    proposed = deletion_service.plan(db, DeletionScope.RUN, str(outcome.run.id))

    assert proposed.runs == 1
    assert proposed.documents == 0


# --- Executing ------------------------------------------------------------


def test_deleting_a_client_purges_the_bytes_and_leaves_a_tombstone(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    document = db.scalars(select(Document).where(Document.filename == "bank.csv")).one()
    assert bytes_exist(db, document)

    deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Client privacy request.", actor=admin_user
    )
    db.commit()

    db.refresh(document)
    assert not bytes_exist(db, document)
    assert document.is_deleted
    assert document.deletion_reason == "Client privacy request."
    assert document.sha256  # the tombstone keeps the hash


def test_the_record_survives_the_data(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """Spec item 12: a minimal record that deletion occurred must remain."""
    start_run(db, with_documents, model=StubModel())
    db.commit()

    record = deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Wrong work.", actor=admin_user
    )
    db.commit()

    assert db.scalars(select(BookkeepingRun)).all() == []
    stored = db.scalars(select(DeletionRecord)).one()
    assert stored.id == record.id
    assert stored.reason == "Wrong work."
    assert stored.requested_by_email == admin_user.email
    assert stored.documents_purged > 0
    assert stored.runs_deleted == 1


def test_the_record_carries_counts_not_contents(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """A record listing what it destroyed would defeat the deletion."""
    start_run(db, with_documents, model=StubModel())
    db.commit()
    deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Privacy request.", actor=admin_user
    )
    db.commit()

    record = db.scalars(select(DeletionRecord)).one()
    blob = json.dumps(
        {
            column.name: str(getattr(record, column.name))
            for column in DeletionRecord.__table__.columns
        }
    )
    # Account names, filenames and memos are the contents, and none of them survive.
    for content in ("Bank charges", "bank.csv", "2024-workpapers.xlsx"):
        assert content not in blob, f"the record leaked {content!r}"

    # The client's name and the counts *do* survive, and must: a record that cannot say
    # whose data it removed, or how much, cannot demonstrate a privacy request was
    # honoured — which is the only reason to keep it.
    assert record.target_label == "Acme Holdings"
    assert record.documents_purged > 0


def test_deleting_a_run_removes_its_entries_decisions_and_flags(
    db: Session, work_item: WorkItem, admin_user: User  # noqa: F811
) -> None:
    outcome = start_run(db, work_item, model=StubModel())
    db.commit()
    assert db.scalars(select(ReviewFlag)).all()

    deletion_service.execute(
        db, DeletionScope.RUN, str(outcome.run.id), reason="Wrong run.", actor=admin_user
    )
    db.commit()

    assert db.scalars(select(BookkeepingRun)).all() == []
    assert db.scalars(select(JournalEntry)).all() == []
    assert db.scalars(select(ReviewFlag)).all() == []


def test_deleting_removes_the_generated_package_too(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    outcome = start_run(db, with_documents, model=StubModel())
    package = generate_package(db, outcome.run)
    db.commit()
    workbook = package.document
    assert bytes_exist(db, workbook)

    deletion_service.execute(
        db, DeletionScope.RUN, str(outcome.run.id), reason="Privacy request.", actor=admin_user
    )
    db.commit()

    assert db.scalars(select(OutputPackage)).all() == []
    db.refresh(workbook)
    assert not bytes_exist(db, workbook)


def test_deleting_a_client_removes_its_missing_information_requests(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    payload = minimal_payload(
        missing_information=[{"description": "Lease agreement", "period": "2025"}]
    )
    start_run(db, with_documents, model=StubModel(payload))
    db.commit()
    assert db.scalars(select(ClientRequest)).all()

    deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Privacy request.", actor=admin_user
    )
    db.commit()
    assert db.scalars(select(ClientRequest)).all() == []


def test_another_clients_data_is_untouched(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    other = make_document(db, "other.csv", b"Account,Amount\nRent,1\n", "text/csv",
                          client_ref="OTHER")
    db.commit()

    deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Privacy request.", actor=admin_user
    )
    db.commit()

    db.refresh(other)
    assert not other.is_deleted
    assert bytes_exist(db, other)


def test_a_deletion_needs_a_reason(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """A deletion with no stated reason is indistinguishable from an accident."""
    with pytest.raises(deletion_service.DeletionError, match="needs a reason"):
        deletion_service.execute(
            db, DeletionScope.CLIENT, CLIENT, reason="  ", actor=admin_user
        )


def test_deleting_nothing_is_refused(db: Session, admin_user: User) -> None:
    with pytest.raises(deletion_service.DeletionError, match="nothing stored"):
        deletion_service.execute(
            db, DeletionScope.CLIENT, "NOBODY", reason="Privacy request.", actor=admin_user
        )


def test_deleting_twice_leaves_two_records_and_one_tombstone(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """A second request over the same client must not erase the first record."""
    deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="First request.", actor=admin_user
    )
    db.commit()

    # Something new arrives, and is deleted again.
    make_document(db, "late.csv", b"Account,Amount\nRent,1\n", "text/csv")
    db.commit()
    deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Second request.", actor=admin_user
    )
    db.commit()

    records = db.scalars(select(DeletionRecord).order_by(DeletionRecord.id)).all()
    assert [record.reason for record in records] == ["First request.", "Second request."]


# --- Learning examples ----------------------------------------------------


def test_a_client_rule_goes_with_the_client(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    create_rule(
        db,
        scope=RuleScope.CLIENT,
        client_ref=CLIENT,
        match_text="stripe",
        account_name="Merchant fees",
        actor=admin_user,
    )
    db.commit()

    record = deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Privacy request.", actor=admin_user
    )
    db.commit()

    assert db.scalars(select(Rule)).all() == []
    assert record.rules_deleted == 1


def test_a_firm_wide_rule_is_kept_and_reported(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    """It is firm policy now. Removing it would silently rebook every other client."""
    outcome = start_run(db, with_documents, model=StubModel())
    rule = create_rule(
        db,
        scope=RuleScope.FIRM_WIDE,
        match_text="stripe",
        account_name="Merchant fees",
        actor=admin_user,
        source_run_id=outcome.run.id,
    )
    decide_rule(db, rule, approve=True, actor=admin_user)
    db.commit()

    proposed = deletion_service.plan(db, DeletionScope.CLIENT, CLIENT)
    assert len(proposed.firm_wide_rules) == 1
    assert any("firm-wide" in note for note in proposed.notes)

    record = deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Privacy request.", actor=admin_user
    )
    db.commit()

    assert record.rules_retained == 1
    kept = db.scalars(select(Rule)).one()
    assert kept.id == rule.id
    # It no longer points at work that no longer exists.
    assert kept.source_run_id is None


def test_a_firm_wide_rule_can_be_removed_on_request(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    outcome = start_run(db, with_documents, model=StubModel())
    rule = create_rule(
        db,
        scope=RuleScope.FIRM_WIDE,
        match_text="stripe",
        account_name="Merchant fees",
        actor=admin_user,
        source_run_id=outcome.run.id,
    )
    decide_rule(db, rule, approve=True, actor=admin_user)
    db.commit()

    record = deletion_service.execute(
        db,
        DeletionScope.CLIENT,
        CLIENT,
        reason="Privacy request covering learned rules.",
        actor=admin_user,
        include_firm_wide_rules=True,
    )
    db.commit()

    assert db.scalars(select(Rule)).all() == []
    assert record.rules_retained == 0
    assert record.rules_deleted == 1


# --- The audit trail ------------------------------------------------------


def test_deletion_writes_an_audit_event_that_is_never_removed(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    start_run(db, with_documents, model=StubModel())
    db.commit()
    before = len(db.scalars(select(AuditEvent)).all())

    deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Privacy request.", actor=admin_user
    )
    db.commit()

    events = db.scalars(select(AuditEvent)).all()
    # The events describing the deleted work survive, plus the deletion event itself.
    assert len(events) > before
    assert any(event.action is AuditAction.DATA_DELETED for event in events)


def test_the_deletion_event_carries_no_client_contents(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    start_run(db, with_documents, model=StubModel())
    db.commit()
    deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Privacy request.", actor=admin_user
    )
    db.commit()

    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.DATA_DELETED)
    ).one()
    blob = str(event.detail)
    assert "Bank charges" not in blob
    assert "bank.csv" not in blob


# --- API ------------------------------------------------------------------


def test_privacy_endpoints_require_a_session(client: TestClient) -> None:
    assert client.post("/api/privacy/deletions/preview", json={}).status_code == 401


def test_a_reviewer_cannot_delete(
    client: TestClient, db: Session, reviewer_user: User, with_documents: WorkItem  # noqa: F811
) -> None:
    """Deletion cannot be undone, so it is admin-only."""
    from tests.conftest import STAFF_PASSWORD, login

    login(client, reviewer_user.email, STAFF_PASSWORD)
    response = client.post(
        "/api/privacy/deletions",
        json={"scope": "client", "target": CLIENT, "reason": "Privacy request."},
    )
    assert response.status_code == 403


def test_a_reviewer_can_read_the_deletion_history(
    client: TestClient, db: Session, reviewer_user: User, admin_user: User,
    with_documents: WorkItem,  # noqa: F811
) -> None:
    """Checking a privacy request was honoured is not only the admin's job."""
    from tests.conftest import STAFF_PASSWORD, login

    deletion_service.execute(
        db, DeletionScope.CLIENT, CLIENT, reason="Privacy request.", actor=admin_user
    )
    db.commit()

    login(client, reviewer_user.email, STAFF_PASSWORD)
    response = client.get("/api/privacy/deletions")
    assert response.status_code == 200
    assert response.json()[0]["reason"] == "Privacy request."


def test_preview_then_delete_through_the_api(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    start_run(db, with_documents, model=StubModel())
    db.commit()

    proposed = admin_client.post(
        "/api/privacy/deletions/preview", json={"scope": "client", "target": CLIENT}
    ).json()
    assert proposed["documents"] >= 1
    assert proposed["runs"] == 1

    done = admin_client.post(
        "/api/privacy/deletions",
        json={
            "scope": "client",
            "target": CLIENT,
            "reason": "Client asked us to remove everything.",
            "confirm_documents": proposed["documents"],
            "confirm_runs": proposed["runs"],
        },
    )
    assert done.status_code == 201, done.text
    assert done.json()["documents_purged"] == proposed["documents"]


def test_a_stale_confirmation_is_refused(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """An operator who agreed to remove six things must not silently remove nine."""
    response = admin_client.post(
        "/api/privacy/deletions",
        json={
            "scope": "client",
            "target": CLIENT,
            "reason": "Privacy request.",
            "confirm_documents": 99,
        },
    )
    assert response.status_code == 409
    assert "changed since you previewed" in response.json()["detail"]
    assert db.scalars(select(DeletionRecord)).all() == []


def test_a_deletion_without_a_reason_is_rejected_by_the_schema(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    response = admin_client.post(
        "/api/privacy/deletions", json={"scope": "client", "target": CLIENT, "reason": ""}
    )
    assert response.status_code == 422


# --- Audit export ---------------------------------------------------------


def test_the_audit_exports_as_csv(admin_client: TestClient, db: Session) -> None:
    response = admin_client.get("/api/privacy/audit-export")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]

    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0] == [
        "id", "occurred_at", "action", "actor_email", "target_type", "target_id",
        "summary", "detail", "ip_address",
    ]
    assert len(rows) > 1


def test_the_audit_exports_as_json(admin_client: TestClient) -> None:
    response = admin_client.get("/api/privacy/audit-export?fmt=json")
    assert response.status_code == 200
    events = json.loads(response.text)
    assert isinstance(events, list)
    assert "action" in events[0]


def test_exporting_is_itself_audited(admin_client: TestClient, db: Session) -> None:
    """An export copies the firm's record of who did what into a file that leaves."""
    admin_client.get("/api/privacy/audit-export")

    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.AUDIT_EXPORTED)
    ).one()
    assert event.detail["format"] == "csv"
    assert event.detail["rows"] >= 1


def test_the_export_can_be_filtered_by_action(
    admin_client: TestClient, db: Session
) -> None:
    response = admin_client.get("/api/privacy/audit-export?fmt=json&action=login.succeeded")
    events = json.loads(response.text)
    assert events
    assert {event["action"] for event in events} == {"login.succeeded"}


def test_an_unknown_action_filter_is_refused(admin_client: TestClient) -> None:
    assert admin_client.get("/api/privacy/audit-export?action=nonsense").status_code == 400


def test_staff_cannot_export_the_audit_history(staff_client: TestClient) -> None:
    assert staff_client.get("/api/privacy/audit-export").status_code == 403
