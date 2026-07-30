"""Document upload, download, deletion and capacity reporting."""

from __future__ import annotations

import io

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditAction, AuditEvent
from app.models.document import Document
from app.models.user import User
from app.storage import get_document_store
from tests.conftest import STAFF_PASSWORD, login

PDF_BYTES = b"%PDF-1.4 pretend bank statement\n"


def upload(client: TestClient, *, name: str = "statement.pdf", data: bytes = PDF_BYTES, **form):
    payload = {"client_ref": "ACME", "work_item_ref": "WI-1", **form}
    return client.post(
        "/api/documents",
        files={"file": (name, io.BytesIO(data), "application/pdf")},
        data=payload,
    )


def test_staff_can_upload_a_document(staff_client: TestClient, db: Session) -> None:
    response = upload(staff_client)
    assert response.status_code == 201, response.text

    body = response.json()
    assert body["filename"] == "statement.pdf"
    assert body["size_bytes"] == len(PDF_BYTES)
    assert len(body["sha256"]) == 64
    assert body["is_deleted"] is False

    stored = db.scalars(select(Document)).one()
    assert get_document_store().exists(stored.storage_key)


def test_upload_is_audited_without_recording_contents(
    staff_client: TestClient, db: Session
) -> None:
    upload(staff_client)
    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.DOCUMENT_RECEIVED)
    ).one()
    assert "statement.pdf" in event.summary
    # Metadata only — the document's contents must never enter the audit log.
    assert "pretend bank statement" not in str(event.detail)
    assert event.detail["size_bytes"] == len(PDF_BYTES)


def test_identical_uploads_are_deduplicated(staff_client: TestClient, db: Session) -> None:
    first = upload(staff_client)
    second = upload(staff_client)
    assert first.status_code == 201
    assert second.json()["id"] == first.json()["id"]
    assert len(db.scalars(select(Document)).all()) == 1


def test_empty_file_is_rejected(staff_client: TestClient) -> None:
    assert upload(staff_client, data=b"").status_code == 400


def test_disallowed_content_type_is_rejected_and_audited(
    staff_client: TestClient, db: Session
) -> None:
    response = staff_client.post(
        "/api/documents",
        files={"file": ("payload.exe", io.BytesIO(b"MZ"), "application/x-msdownload")},
        data={"client_ref": "ACME"},
    )
    assert response.status_code == 400
    assert db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.DOCUMENT_REJECTED)
    ).all()


def test_oversized_upload_is_rejected(staff_client: TestClient) -> None:
    # The configured limit is 50 MB; 51 MB of zeros trips it without being slow.
    response = upload(staff_client, data=b"\0" * (51 * 1024 * 1024))
    assert response.status_code == 400
    assert "limit" in response.json()["detail"].lower()


def test_download_returns_the_bytes_and_is_audited(staff_client: TestClient, db: Session) -> None:
    document_id = upload(staff_client).json()["id"]

    response = staff_client.get(f"/api/documents/{document_id}/content")
    assert response.status_code == 200
    assert response.content == PDF_BYTES
    assert "statement.pdf" in response.headers["content-disposition"]

    assert db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.DOCUMENT_READ)
    ).all()


def test_listing_filters_by_work_item(staff_client: TestClient) -> None:
    upload(staff_client, name="a.pdf", data=b"first document")
    upload(staff_client, name="b.pdf", data=b"second document", work_item_ref="WI-2")

    assert len(staff_client.get("/api/documents").json()) == 2
    scoped = staff_client.get("/api/documents", params={"work_item_ref": "WI-2"}).json()
    assert len(scoped) == 1 and scoped[0]["filename"] == "b.pdf"


def test_only_an_admin_can_delete(staff_client: TestClient) -> None:
    document_id = upload(staff_client).json()["id"]
    response = staff_client.request(
        "DELETE", f"/api/documents/{document_id}", json={"reason": "wrong client"}
    )
    assert response.status_code == 403


def test_deletion_purges_bytes_but_keeps_the_record(admin_client: TestClient, db: Session) -> None:
    """Spec item 12: remove the raw file, keep a minimal record that deletion occurred."""
    document_id = upload(admin_client).json()["id"]
    storage_key = db.get(Document, document_id).storage_key
    assert get_document_store().exists(storage_key)

    response = admin_client.request(
        "DELETE",
        f"/api/documents/{document_id}",
        json={"reason": "client requested removal"},
    )
    assert response.status_code == 200

    # Bytes gone.
    assert get_document_store().exists(storage_key) is False

    # Record kept, with the reason.
    db.expire_all()
    tombstone = db.get(Document, document_id)
    assert tombstone.is_deleted is True
    assert tombstone.deletion_reason == "client requested removal"
    assert tombstone.sha256 and tombstone.size_bytes

    # And the audit event survives.
    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.DOCUMENT_DELETED)
    ).one()
    assert "client requested removal" in event.summary


def test_downloading_a_deleted_document_returns_gone(admin_client: TestClient) -> None:
    document_id = upload(admin_client).json()["id"]
    admin_client.request(
        "DELETE", f"/api/documents/{document_id}", json={"reason": "no longer needed"}
    )
    assert admin_client.get(f"/api/documents/{document_id}/content").status_code == 410


def test_deletion_requires_a_reason(admin_client: TestClient) -> None:
    document_id = upload(admin_client).json()["id"]
    response = admin_client.request("DELETE", f"/api/documents/{document_id}", json={"reason": ""})
    assert response.status_code == 422


def test_storage_usage_reports_against_the_capacity_target(admin_client: TestClient) -> None:
    upload(admin_client, name="a.pdf", data=b"one")
    upload(admin_client, name="b.pdf", data=b"two")

    body = admin_client.get("/api/storage/usage").json()
    assert body["backend"] == "local"
    assert body["live_documents"] == 2
    assert body["object_count"] == 2
    assert body["capacity_target"] == 10_000
    assert body["percent_of_target"] < 1


def test_viewer_cannot_upload_or_list(client: TestClient, viewer_user: User) -> None:
    login(client, viewer_user.email, STAFF_PASSWORD)
    assert upload(client).status_code == 403
    assert client.get("/api/documents").status_code == 403


def test_document_endpoints_require_a_session(client: TestClient) -> None:
    assert client.get("/api/documents").status_code == 401
    assert client.get("/api/storage/usage").status_code == 401
