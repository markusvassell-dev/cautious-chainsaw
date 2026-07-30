"""Karbon work item discovery and document ingestion.

Karbon is stubbed rather than called. What matters here is the logic the real API cannot
teach us: which titles come into scope, that repeat polling does not duplicate documents,
and that one client's broken work item does not stop the others.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.karbon.client import KarbonError
from app.models.audit import AuditAction, AuditEvent
from app.models.document import Document, DocumentSource
from app.models.user import User
from app.models.work_item import SyncState, WorkItem
from app.services.karbon_sync import discover_work_items, match_pattern, sync_all, sync_work_item
from tests.conftest import STAFF_PASSWORD, login

PDF = b"%PDF-1.4 karbon-sourced bank statement\n"


class StubKarbon:
    """Stands in for KarbonClient with whatever the test needs it to return."""

    def __init__(
        self,
        work_items: list[dict[str, Any]] | None = None,
        documents: dict[str, list[dict[str, Any]]] | None = None,
        *,
        configured: bool = True,
        raise_on_list: bool = False,
    ) -> None:
        self._work_items = work_items or []
        self._documents = documents or {}
        self.configured = configured
        self._raise_on_list = raise_on_list
        self.downloads = 0

    def list_work_items(self, top: int = 200) -> list[dict[str, Any]]:
        if self._raise_on_list:
            raise KarbonError("Karbon unavailable")
        return self._work_items

    def list_work_item_documents(self, work_item_key: str) -> list[dict[str, Any]]:
        return self._documents.get(work_item_key, [])

    def download_document(self, download_path: str) -> bytes | None:
        self.downloads += 1
        if download_path == "broken":
            return None
        return PDF


def work_item_payload(key: str, title: str, **extra: Any) -> dict[str, Any]:
    return {
        "WorkItemKey": key,
        "Title": title,
        "ClientKey": "ACME",
        "ClientName": "Acme Holdings",
        "AssigneeEmailAddress": "staff@example.com",
        **extra,
    }


def document_payload(doc_id: str, filename: str, **extra: Any) -> dict[str, Any]:
    return {
        "DocumentKey": doc_id,
        "FileName": filename,
        "ContentType": "application/pdf",
        "DownloadUrl": f"Documents/{doc_id}/content",
        **extra,
    }


# --- Pattern matching (spec item 4) ---------------------------------------


@pytest.mark.parametrize(
    "title,expected",
    [
        ("2025 Client Bookkeeping", True),
        ("client-bookkeeping 2025", True),
        ("T2 Bookkeeping - Acme", True),
        ("Corporate Tax Bookkeeping", True),
        ("BOOKKEEPING", True),  # case-insensitive
        ("Annual audit", False),
        ("Payroll run", False),
    ],
)
def test_pattern_matching(title: str, expected: bool) -> None:
    patterns = ["client-bookkeeping", "client bookkeeping", "bookkeeping", "T2 bookkeeping"]
    assert bool(match_pattern(title, patterns)) is expected


# --- Discovery ------------------------------------------------------------


def test_discovery_mirrors_only_matching_work_items(db: Session) -> None:
    client = StubKarbon(
        [
            work_item_payload("WI-1", "2025 Client Bookkeeping"),
            work_item_payload("WI-2", "Annual audit"),
            work_item_payload("WI-3", "T2 Bookkeeping - Acme"),
        ]
    )
    result = discover_work_items(db, client)

    assert result["created"] == 2
    keys = {item.karbon_key for item in db.scalars(select(WorkItem))}
    assert keys == {"WI-1", "WI-3"}


def test_discovery_is_idempotent(db: Session) -> None:
    client = StubKarbon([work_item_payload("WI-1", "2025 Client Bookkeeping")])
    discover_work_items(db, client)
    second = discover_work_items(db, client)

    assert second["created"] == 0
    assert len(db.scalars(select(WorkItem)).all()) == 1


def test_discovery_refreshes_mirrored_fields(db: Session) -> None:
    discover_work_items(db, StubKarbon([work_item_payload("WI-1", "2025 Client Bookkeeping")]))
    discover_work_items(
        db,
        StubKarbon(
            [work_item_payload("WI-1", "2025 Client Bookkeeping", WorkStatus="In Progress")]
        ),
    )
    assert db.scalar(select(WorkItem)).karbon_status == "In Progress"


def test_a_pinned_work_item_keeps_its_scope(db: Session) -> None:
    """An admin's deliberate choice must survive the next discovery run."""
    discover_work_items(db, StubKarbon([work_item_payload("WI-1", "2025 Client Bookkeeping")]))
    work_item = db.scalar(select(WorkItem))
    work_item.in_scope = False
    work_item.scope_is_pinned = True
    db.commit()

    discover_work_items(db, StubKarbon([work_item_payload("WI-1", "2025 Client Bookkeeping")]))
    db.expire_all()
    assert db.scalar(select(WorkItem)).in_scope is False


def test_discovery_records_an_audit_event(db: Session) -> None:
    discover_work_items(db, StubKarbon([work_item_payload("WI-1", "2025 Client Bookkeeping")]))
    assert db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.WORK_ITEM_DISCOVERED)
    ).all()


# --- Document ingestion ---------------------------------------------------


def test_documents_are_ingested_and_stored(db: Session) -> None:
    client = StubKarbon(
        [work_item_payload("WI-1", "2025 Client Bookkeeping")],
        {"WI-1": [document_payload("D1", "january.pdf")]},
    )
    discover_work_items(db, client)
    work_item = db.scalar(select(WorkItem))

    assert sync_work_item(db, work_item, client) == 1
    db.commit()

    document = db.scalars(select(Document)).one()
    assert document.filename == "january.pdf"
    assert document.source is DocumentSource.KARBON
    assert document.karbon_document_id == "D1"
    assert document.work_item_ref == "WI-1"
    assert document.size_bytes == len(PDF)


def test_repeat_sync_does_not_re_ingest(db: Session) -> None:
    """Polling the same work item repeatedly must not duplicate documents."""
    client = StubKarbon(
        [work_item_payload("WI-1", "2025 Client Bookkeeping")],
        {"WI-1": [document_payload("D1", "january.pdf")]},
    )
    discover_work_items(db, client)
    work_item = db.scalar(select(WorkItem))

    sync_work_item(db, work_item, client)
    db.commit()
    assert sync_work_item(db, work_item, client) == 0
    db.commit()

    assert len(db.scalars(select(Document)).all()) == 1
    assert client.downloads == 1  # the second pass did not even download


def test_a_new_document_on_a_synced_work_item_is_picked_up(db: Session) -> None:
    documents = {"WI-1": [document_payload("D1", "january.pdf")]}
    client = StubKarbon([work_item_payload("WI-1", "2025 Client Bookkeeping")], documents)
    discover_work_items(db, client)
    work_item = db.scalar(select(WorkItem))
    sync_work_item(db, work_item, client)
    db.commit()

    documents["WI-1"].append(document_payload("D2", "february.pdf"))
    assert sync_work_item(db, work_item, client) == 1
    db.commit()
    assert len(db.scalars(select(Document)).all()) == 2


def test_unsupported_document_types_are_rejected_and_audited(db: Session) -> None:
    client = StubKarbon(
        [work_item_payload("WI-1", "2025 Client Bookkeeping")],
        {"WI-1": [document_payload("D1", "tool.exe", ContentType="application/x-msdownload")]},
    )
    discover_work_items(db, client)
    work_item = db.scalar(select(WorkItem))

    assert sync_work_item(db, work_item, client) == 0
    db.commit()
    assert db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.DOCUMENT_REJECTED)
    ).all()


def test_a_failed_download_is_skipped_without_stopping_the_rest(db: Session) -> None:
    client = StubKarbon(
        [work_item_payload("WI-1", "2025 Client Bookkeeping")],
        {
            "WI-1": [
                document_payload("D1", "broken.pdf", DownloadUrl="broken"),
                document_payload("D2", "good.pdf"),
            ]
        },
    )
    discover_work_items(db, client)
    work_item = db.scalar(select(WorkItem))

    assert sync_work_item(db, work_item, client) == 1
    db.commit()
    assert db.scalars(select(Document)).one().filename == "good.pdf"


def test_sync_state_is_recorded(db: Session) -> None:
    client = StubKarbon(
        [work_item_payload("WI-1", "2025 Client Bookkeeping")],
        {"WI-1": [document_payload("D1", "january.pdf")]},
    )
    discover_work_items(db, client)
    work_item = db.scalar(select(WorkItem))
    sync_work_item(db, work_item, client)
    db.commit()

    db.expire_all()
    refreshed = db.scalar(select(WorkItem))
    assert refreshed.sync_state is SyncState.OK
    assert refreshed.last_synced_at is not None
    assert refreshed.documents_ingested == 1


# --- Whole-run behaviour --------------------------------------------------


def test_sync_all_skips_cleanly_when_karbon_is_not_configured(db: Session) -> None:
    result = sync_all(db, StubKarbon(configured=False))
    assert result["skipped"] == 1 and result["synced"] == 0


def test_sync_all_reports_a_discovery_failure_without_raising(db: Session) -> None:
    result = sync_all(db, StubKarbon(raise_on_list=True))
    assert result["failed"] == 1
    assert "error" in result


def test_sync_all_processes_every_in_scope_work_item(db: Session) -> None:
    client = StubKarbon(
        [
            work_item_payload("WI-1", "2025 Client Bookkeeping"),
            work_item_payload("WI-2", "T2 Bookkeeping - Beta"),
        ],
        {
            "WI-1": [document_payload("D1", "a.pdf")],
            "WI-2": [document_payload("D2", "b.pdf")],
        },
    )
    result = sync_all(db, client)
    assert result["synced"] == 2
    assert result["documents"] == 2


# --- API ------------------------------------------------------------------


def test_work_items_endpoint_lists_in_scope_items(staff_client: TestClient, db: Session) -> None:
    discover_work_items(db, StubKarbon([work_item_payload("WI-1", "2025 Client Bookkeeping")]))

    response = staff_client.get("/api/work-items")
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1 and body[0]["karbon_key"] == "WI-1"


def test_scope_can_be_pinned_through_the_api(
    admin_client: TestClient, db: Session
) -> None:
    discover_work_items(db, StubKarbon([work_item_payload("WI-1", "2025 Client Bookkeeping")]))
    work_item_id = db.scalar(select(WorkItem)).id

    response = admin_client.patch(
        f"/api/work-items/{work_item_id}/scope", json={"in_scope": False, "pin": True}
    )
    assert response.status_code == 200
    assert response.json()["in_scope"] is False
    assert response.json()["scope_is_pinned"] is True


def test_staff_cannot_change_scope(staff_client: TestClient, db: Session) -> None:
    discover_work_items(db, StubKarbon([work_item_payload("WI-1", "2025 Client Bookkeeping")]))
    work_item_id = db.scalar(select(WorkItem)).id
    response = staff_client.patch(
        f"/api/work-items/{work_item_id}/scope", json={"in_scope": False}
    )
    assert response.status_code == 403


def test_work_item_documents_endpoint(staff_client: TestClient, db: Session) -> None:
    client = StubKarbon(
        [work_item_payload("WI-1", "2025 Client Bookkeeping")],
        {"WI-1": [document_payload("D1", "january.pdf")]},
    )
    sync_all(db, client)
    work_item_id = db.scalar(select(WorkItem)).id

    response = staff_client.get(f"/api/work-items/{work_item_id}/documents")
    assert response.status_code == 200
    assert response.json()[0]["filename"] == "january.pdf"


def test_work_item_endpoints_require_a_session(client: TestClient) -> None:
    assert client.get("/api/work-items").status_code == 401


def test_viewer_cannot_list_work_items(client: TestClient, viewer_user: User) -> None:
    login(client, viewer_user.email, STAFF_PASSWORD)
    assert client.get("/api/work-items").status_code == 403
