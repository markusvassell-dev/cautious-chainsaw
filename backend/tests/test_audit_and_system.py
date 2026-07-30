"""Audit logging, the capability endpoint, and the accounting adapter stubs."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.integrations.accounting.base import get_adapter
from app.integrations.karbon import capabilities as karbon_capabilities
from app.models.audit import AuditAction, AuditEvent, scrub_detail
from app.models.user import User
from worker.tasks import heartbeat

# --- Audit log ------------------------------------------------------------


def test_audit_scrubs_credential_like_keys() -> None:
    cleaned = scrub_detail(
        {
            "password": "hunter2",
            "api_key": "sk-live-abc",
            "Authorization": "Bearer xyz",
            "reason": "bad_password",
            "count": 3,
        }
    )
    assert cleaned == {"reason": "bad_password", "count": 3}


def test_write_audit_event_records_actor_and_target(db: Session, admin_user: User) -> None:
    write_audit_event(
        db,
        action=AuditAction.USER_UPDATED,
        actor=admin_user,
        target_type="user",
        target_id=42,
        summary="Updated something",
        detail={"field": "role", "secret": "should-be-dropped"},
        commit=True,
    )
    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.USER_UPDATED)
    ).one()
    assert event.actor_id == admin_user.id
    assert event.actor_email == admin_user.email
    assert event.target_type == "user"
    assert event.target_id == "42"
    assert event.detail == {"field": "role"}


def test_successful_login_writes_an_audit_event(admin_client: TestClient, db: Session) -> None:
    events = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.LOGIN_SUCCEEDED)
    ).all()
    assert len(events) == 1
    assert events[0].summary.endswith("logged in")


def test_user_creation_is_audited(admin_client: TestClient, db: Session) -> None:
    admin_client.post(
        "/api/users",
        json={"email": "audited@example.com", "password": "AuditedPass1", "role": "staff"},
    )
    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.USER_CREATED)
    ).one()
    assert "audited@example.com" in event.summary
    assert "AuditedPass1" not in str(event.detail)


def test_audit_endpoint_returns_events_newest_first(admin_client: TestClient) -> None:
    created = admin_client.post(
        "/api/users",
        json={"email": "later@example.com", "password": "LaterPass123", "role": "staff"},
    )
    assert created.status_code == 201, created.text

    response = admin_client.get("/api/audit")
    assert response.status_code == 200
    events = response.json()
    assert len(events) >= 2
    timestamps = [event["occurred_at"] for event in events]
    assert timestamps == sorted(timestamps, reverse=True)


def test_audit_endpoint_filters_by_action(admin_client: TestClient) -> None:
    response = admin_client.get("/api/audit", params={"action": "login.succeeded"})
    assert response.status_code == 200
    assert all(event["action"] == "login.succeeded" for event in response.json())


def test_audit_endpoint_rejects_unknown_action_without_erroring(
    admin_client: TestClient,
) -> None:
    response = admin_client.get("/api/audit", params={"action": "not.a.real.action"})
    assert response.status_code == 200
    assert response.json() == []


def test_there_is_no_endpoint_to_modify_the_audit_trail(admin_client: TestClient) -> None:
    """The audit trail is append-only by API surface, not just by convention."""
    assert admin_client.post("/api/audit", json={}).status_code in (404, 405)
    assert admin_client.delete("/api/audit/1").status_code in (404, 405)


# --- Karbon capability reporting -----------------------------------------


def test_capability_endpoint_degrades_gracefully_without_credentials(
    admin_client: TestClient,
) -> None:
    """No credentials must produce a clear report, not a 500."""
    karbon_capabilities.reset_cache()
    response = admin_client.get("/api/karbon/capabilities")
    assert response.status_code == 200

    body = response.json()
    assert body["configured"] is False
    assert body["capabilities"][0]["status"] == "not_configured"
    # The message must say where to get the credentials, not just that they are absent.
    detail = body["capabilities"][0]["detail"]
    assert "KARBON_APPLICATION_ID" in detail and "Connected Apps" in detail


def test_capability_snapshot_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    karbon_capabilities.reset_cache()
    first = karbon_capabilities.get_capabilities()
    second = karbon_capabilities.get_capabilities()
    assert first is second

    karbon_capabilities.reset_cache()
    assert karbon_capabilities.get_capabilities() is not first


def test_runtime_settings_never_expose_secrets(admin_client: TestClient) -> None:
    response = admin_client.get("/api/settings/runtime")
    assert response.status_code == 200
    body = response.json()
    assert "karbon_bearer_token" not in body
    assert "anthropic_api_key" not in body
    assert "secret_key" not in body
    # It reports *whether* things are configured, not what they are.
    assert body["karbon_configured"] is False
    assert body["ai_configured"] is False


# --- Worker ---------------------------------------------------------------


def test_heartbeat_task_writes_an_audit_event(db: Session) -> None:
    result = heartbeat()
    assert result["status"] == "ok"

    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.WORKER_HEARTBEAT)
    ).one()
    assert event.actor_email == "system"
    assert event.target_id == "heartbeat"


# --- Accounting adapters (spec item 15) -----------------------------------


def test_accounting_adapters_are_declared_but_not_implemented() -> None:
    for name in ("quickbooks", "xero", "sage", "caseware", "taxprep"):
        adapter = get_adapter(name)
        assert adapter.is_available() is False
        with pytest.raises(NotImplementedError):
            adapter.fetch_chart_of_accounts("client-1")


def test_unknown_accounting_platform_raises() -> None:
    with pytest.raises(KeyError):
        get_adapter("myob")
