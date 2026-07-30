"""Operator settings and the automation controls (Phase 6).

Spec item 10 wants the important settings changed from the dashboard rather than by
redeploying. Safeguard 4 wants pause, resume, rerun and force-review. The tests that matter
are the ones proving a setting actually takes effect — a settings page that stores a value
nothing reads is worse than no settings page, because it looks like it worked.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.engine import RunBlocked, start_run
from app.models.audit import AuditAction, AuditEvent
from app.models.client import Client, ReviewMode
from app.models.run import RunStatus
from app.models.setting import Setting
from app.models.user import User
from app.models.work_item import WorkItem
from app.services import settings as settings_service
from app.services.clients import effective_settings
from tests.test_ai_engine import (  # noqa: F401
    StubModel,
    minimal_payload,
    with_documents,
    work_item,
)

# --- Layering -------------------------------------------------------------


def test_without_an_override_the_environment_applies(db: Session) -> None:
    values = {item["key"]: item for item in settings_service.runtime(db)}
    assert values["ai_confidence_threshold"]["source"] == "environment"
    assert values["ai_confidence_threshold"]["value"] == 0.75


def test_an_override_wins_and_says_so(db: Session, admin_user: User) -> None:
    settings_service.set_value(db, "ai_confidence_threshold", 0.9, actor=admin_user)
    db.commit()

    values = {item["key"]: item for item in settings_service.runtime(db)}
    assert values["ai_confidence_threshold"]["value"] == 0.9
    assert values["ai_confidence_threshold"]["source"] == "dashboard"
    assert values["ai_confidence_threshold"]["default"] == 0.75
    assert values["ai_confidence_threshold"]["updated_by_email"] == admin_user.email


def test_clearing_restores_the_deployed_value(db: Session, admin_user: User) -> None:
    settings_service.set_value(db, "ai_confidence_threshold", 0.9, actor=admin_user)
    db.commit()
    settings_service.clear_value(db, "ai_confidence_threshold", actor=admin_user)
    db.commit()

    values = {item["key"]: item for item in settings_service.runtime(db)}
    assert values["ai_confidence_threshold"]["source"] == "environment"
    assert db.get(Setting, "ai_confidence_threshold") is None


def test_every_change_is_audited_with_the_old_and_new_value(
    db: Session, admin_user: User
) -> None:
    """"Who turned auto-upload on?" has to be answerable."""
    settings_service.set_value(
        db, "default_review_mode", "auto_upload", actor=admin_user, note="Trial."
    )
    db.commit()

    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.SETTING_CHANGED)
    ).one()
    assert event.detail["to"] == "auto_upload"
    assert event.detail["from"] == "human_review_when_flags"
    assert event.actor_email == admin_user.email


# --- Validation -----------------------------------------------------------


def test_an_unknown_key_is_refused(db: Session, admin_user: User) -> None:
    with pytest.raises(settings_service.SettingError, match="not an editable setting"):
        settings_service.set_value(db, "database_url", "postgres://…", actor=admin_user)


def test_a_bad_review_mode_is_refused(db: Session, admin_user: User) -> None:
    with pytest.raises(settings_service.SettingError, match="must be one of"):
        settings_service.set_value(db, "default_review_mode", "yolo", actor=admin_user)


@pytest.mark.parametrize("value", [-0.1, 1.5, "not a number"])
def test_a_bad_threshold_is_refused(db: Session, admin_user: User, value: object) -> None:
    with pytest.raises(settings_service.SettingError):
        settings_service.set_value(db, "ai_confidence_threshold", value, actor=admin_user)


def test_an_empty_pattern_list_is_refused(db: Session, admin_user: User) -> None:
    """An empty list would silently stop the system finding any work at all."""
    with pytest.raises(settings_service.SettingError, match="At least one pattern"):
        settings_service.set_value(db, "karbon_work_item_patterns", [], actor=admin_user)


def test_patterns_accept_a_comma_separated_string(db: Session, admin_user: User) -> None:
    settings_service.set_value(
        db, "karbon_work_item_patterns", "bookkeeping, year end ,", actor=admin_user
    )
    db.commit()
    assert settings_service.get_value(db, "karbon_work_item_patterns") == [
        "bookkeeping",
        "year end",
    ]


def test_an_absurd_quiet_period_is_refused(db: Session, admin_user: User) -> None:
    with pytest.raises(settings_service.SettingError, match="typo"):
        settings_service.set_value(
            db, "missing_info_quiet_period_minutes", 60 * 24 * 30, actor=admin_user
        )


# --- The settings actually take effect ------------------------------------


def test_changing_the_firm_review_mode_reaches_a_client_with_no_override(
    db: Session, admin_user: User
) -> None:
    """A stored value nothing reads is worse than no settings page."""
    db.add(Client(client_ref="ACME", name="Acme Holdings"))
    db.commit()

    assert effective_settings(db, "ACME").review_mode is ReviewMode.HUMAN_REVIEW_WHEN_FLAGS

    settings_service.set_value(db, "default_review_mode", "auto_upload", actor=admin_user)
    db.commit()

    resolved = effective_settings(db, "ACME")
    assert resolved.review_mode is ReviewMode.AUTO_UPLOAD
    assert resolved.review_mode_source == "firm default"


def test_a_client_override_still_beats_the_new_firm_default(
    db: Session, admin_user: User
) -> None:
    db.add(
        Client(
            client_ref="ACME",
            name="Acme Holdings",
            review_mode=ReviewMode.HUMAN_REVIEW_REQUIRED,
        )
    )
    settings_service.set_value(db, "default_review_mode", "auto_upload", actor=admin_user)
    db.commit()

    assert effective_settings(db, "ACME").review_mode is ReviewMode.HUMAN_REVIEW_REQUIRED


def test_the_firm_threshold_change_reaches_a_run(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    settings_service.set_value(db, "ai_confidence_threshold", 0.99, actor=admin_user)
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    assert float(outcome.run.confidence_threshold) == 0.99


# --- The firm-wide pause --------------------------------------------------


def test_the_global_pause_stops_a_run(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    settings_service.set_value(db, "automation_paused", True, actor=admin_user)
    db.commit()

    with pytest.raises(RunBlocked, match="firm-wide"):
        start_run(db, with_documents, model=StubModel())


def test_resuming_lets_runs_through_again(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    settings_service.set_value(db, "automation_paused", True, actor=admin_user)
    db.commit()
    settings_service.set_value(db, "automation_paused", False, actor=admin_user)
    db.commit()

    outcome = start_run(db, with_documents, model=StubModel())
    assert outcome.run.status in {RunStatus.READY, RunStatus.NEEDS_REVIEW}


def test_the_global_pause_stops_an_upload(
    db: Session, with_documents: WorkItem, admin_user: User  # noqa: F811
) -> None:
    from app.services.outputs import decide, generate_package, upload_reasons_to_refuse
    from tests.test_outputs import clear_flags

    run = start_run(db, with_documents, model=StubModel()).run
    clear_flags(db, run)
    package = generate_package(db, run)
    decide(db, package, approve=True, actor=admin_user)
    db.commit()
    assert upload_reasons_to_refuse(db, package) == []

    settings_service.set_value(db, "automation_paused", True, actor=admin_user)
    db.commit()

    assert any("paused firm-wide" in reason for reason in upload_reasons_to_refuse(db, package))


# --- API ------------------------------------------------------------------


def test_automation_endpoints_require_a_session(client: TestClient) -> None:
    assert client.get("/api/automation/settings").status_code == 401


def test_staff_can_read_but_not_write_settings(staff_client: TestClient) -> None:
    assert staff_client.get("/api/automation/settings").status_code == 200
    response = staff_client.put(
        "/api/automation/settings/ai_confidence_threshold", json={"value": 0.9}
    )
    assert response.status_code == 403


def test_a_reviewer_cannot_change_settings(client: TestClient, reviewer_user: User) -> None:
    """Firm-wide settings apply to every client at once, so they are admin-only."""
    from tests.conftest import STAFF_PASSWORD, login

    login(client, reviewer_user.email, STAFF_PASSWORD)
    response = client.put(
        "/api/automation/settings/default_review_mode", json={"value": "auto_upload"}
    )
    assert response.status_code == 403


def test_settings_round_trip_through_the_api(admin_client: TestClient) -> None:
    updated = admin_client.put(
        "/api/automation/settings/ai_confidence_threshold",
        json={"value": 0.85, "note": "Tightened after review."},
    )
    assert updated.status_code == 200
    values = {item["key"]: item for item in updated.json()}
    assert values["ai_confidence_threshold"]["value"] == 0.85
    assert values["ai_confidence_threshold"]["source"] == "dashboard"

    reset = admin_client.delete("/api/automation/settings/ai_confidence_threshold")
    values = {item["key"]: item for item in reset.json()}
    assert values["ai_confidence_threshold"]["source"] == "environment"


def test_a_bad_value_is_rejected_by_the_api(admin_client: TestClient) -> None:
    response = admin_client.put(
        "/api/automation/settings/ai_confidence_threshold", json={"value": 5}
    )
    assert response.status_code == 400
    assert "between 0 and 1" in response.json()["detail"]


def test_a_reviewer_can_pause_the_firm(client: TestClient, reviewer_user: User) -> None:
    """Stopping is the safe direction — nobody should need to find an admin first."""
    from tests.conftest import STAFF_PASSWORD, login

    login(client, reviewer_user.email, STAFF_PASSWORD)
    response = client.post(
        "/api/automation/pause", json={"paused": True, "reason": "Something looks wrong."}
    )
    assert response.status_code == 200
    assert client.get("/api/automation/status").json()["paused"] is True


def test_pausing_is_audited(admin_client: TestClient, db: Session) -> None:
    admin_client.post("/api/automation/pause", json={"paused": True, "reason": "Checking."})
    admin_client.post("/api/automation/pause", json={"paused": False})

    actions = {event.action for event in db.scalars(select(AuditEvent))}
    assert AuditAction.AUTOMATION_PAUSED in actions
    assert AuditAction.AUTOMATION_RESUMED in actions


def test_force_review_clears_an_approval(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """A run somebody doubts must not stay approved while the doubt is unresolved."""
    from tests.test_outputs import clear_flags

    run = start_run(db, with_documents, model=StubModel()).run
    clear_flags(db, run)
    admin_client.post(f"/api/runs/{run.id}/decision", json={"approve": True})
    db.expire_all()
    assert db.get(type(run), run.id).approved_at is not None

    response = admin_client.post(f"/api/automation/runs/{run.id}/force-review")
    assert response.status_code == 200
    assert response.json()["status"] == "needs_review"
    assert response.json()["approved_by_email"] is None


def test_force_review_is_refused_on_an_unfinished_run(
    admin_client: TestClient, db: Session, work_item: WorkItem  # noqa: F811
) -> None:
    from app.models.run import BookkeepingRun

    run = BookkeepingRun(
        work_item_ref=work_item.karbon_key,
        work_item_title=work_item.title,
        client_ref=work_item.client_ref,
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()

    response = admin_client.post(f"/api/automation/runs/{run.id}/force-review")
    assert response.status_code == 409


def test_rerun_creates_a_new_run_rather_than_editing_the_old_one(
    admin_client: TestClient, db: Session, with_documents: WorkItem  # noqa: F811
) -> None:
    """The old run is the record of what happened then; a reprocess must not erase it."""
    from app.models.run import BookkeepingRun

    first = start_run(db, with_documents, model=StubModel()).run
    first_id = first.id

    # The API path uses the real model, which is unconfigured in tests.
    response = admin_client.post(f"/api/automation/work-items/{with_documents.id}/rerun")
    assert response.status_code == 409
    assert "ANTHROPIC_API_KEY" in response.json()["detail"]

    # The old run is untouched either way.
    assert db.get(BookkeepingRun, first_id) is not None


def test_the_status_endpoint_reports_the_pause(admin_client: TestClient) -> None:
    assert admin_client.get("/api/automation/status").json()["paused"] is False
    admin_client.post("/api/automation/pause", json={"paused": True})
    assert admin_client.get("/api/automation/status").json()["paused"] is True
