"""Discovering Karbon work items and ingesting their documents.

**Why this polls rather than subscribing.** Karbon's published webhook events cover notes,
contacts, organizations, client groups, work items, users and invoices — a document upload
is not among them. Since document upload is the spec's primary trigger, the safe design is
a poll, and `scripts/karbon_probe.py` exists to confirm whether a webhook is available
after all. If it turns out one is, the subscription becomes a second way to call
`sync_work_item` and nothing else here changes.

Two properties matter more than speed:

* **One client's failure must not stop the others.** Each work item syncs inside its own
  try/except and records its own error state.
* **Re-running must be safe.** Ingestion is keyed on the document's content hash and its
  Karbon id, so polling the same work item repeatedly does not duplicate anything.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.audit import write_audit_event
from app.integrations.karbon.client import KarbonClient, KarbonError
from app.models.audit import AuditAction
from app.models.document import Document, DocumentKind, DocumentSource
from app.models.work_item import SyncState, WorkItem
from app.services.clients import ensure_client
from app.services.settings import get_value as get_setting
from app.storage import (
    DocumentTooLarge,
    RejectedContent,
    StorageError,
    UnsupportedContentType,
    build_key,
    check_content,
    check_content_type,
    get_document_store,
)

logger = logging.getLogger(__name__)


def _field(item: dict[str, Any], *names: str, default: str = "") -> str:
    """Case-insensitive field lookup across candidate names.

    Karbon's field naming is not identical across tenants and endpoints, so callers name
    every plausible key rather than assuming one.
    """
    lowered = {key.lower(): value for key, value in item.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value not in (None, ""):
            return str(value)
    return default


def match_pattern(title: str, patterns: list[str]) -> str:
    """Return the first pattern the title contains, or "" for no match.

    Case-insensitive substring — that is what "flexible naming logic" means here, and the
    patterns themselves are operator-editable (spec item 4).
    """
    lowered = title.lower()
    for pattern in patterns:
        if pattern.strip() and pattern.strip().lower() in lowered:
            return pattern.strip()
    return ""


def discover_work_items(db: Session, client: KarbonClient | None = None) -> dict[str, int]:
    """Find in-scope work items in Karbon and mirror them locally.

    Returns counts of what was seen, created and updated.
    """
    client = client or KarbonClient()
    # Read through the settings service so the Settings page actually governs which work
    # items get picked up (spec item 4 calls this "easy to change later from the dashboard").
    patterns = get_setting(db, "karbon_work_item_patterns")

    try:
        items = client.list_work_items()
    except KarbonError as exc:
        logger.error("Could not list Karbon work items: %s", exc)
        raise

    created = updated = 0
    for item in items:
        karbon_key = _field(item, "WorkItemKey", "Key", "Id")
        if not karbon_key:
            continue

        title = _field(item, "Title", "Name", "WorkTitle")
        matched = match_pattern(title, patterns)

        existing = db.scalar(select(WorkItem).where(WorkItem.karbon_key == karbon_key))
        if existing is None:
            if not matched:
                # Not a bookkeeping work item; nothing to mirror.
                continue
            work_item = WorkItem(
                karbon_key=karbon_key,
                title=title,
                client_ref=_field(item, "ClientKey", "ClientId", "ContactKey", "OrganizationKey"),
                client_name=_field(item, "ClientName", "Client", "OrganizationName"),
                assignee_email=_field(item, "AssigneeEmailAddress", "AssigneeEmail", "OwnerEmail"),
                karbon_status=_field(item, "WorkStatus", "Status", "PrimaryStatus"),
                in_scope=True,
                matched_pattern=matched,
            )
            db.add(work_item)
            # A client row is created alongside, so per-client settings and prior-year
            # baselines have somewhere to live without anyone typing the client in first.
            ensure_client(db, work_item.client_ref, work_item.client_name)
            created += 1
            write_audit_event(
                db,
                action=AuditAction.WORK_ITEM_DISCOVERED,
                actor_email="system",
                target_type="work_item",
                target_id=karbon_key,
                summary=f"Discovered work item {title!r}",
                detail={"matched_pattern": matched},
            )
            continue

        # Refresh the mirrored fields. Scope is left alone when an admin has pinned it —
        # a pattern change should not silently undo a deliberate decision.
        existing.title = title or existing.title
        existing.client_name = (
            _field(item, "ClientName", "Client", "OrganizationName") or existing.client_name
        )
        existing.assignee_email = (
            _field(item, "AssigneeEmailAddress", "AssigneeEmail", "OwnerEmail")
            or existing.assignee_email
        )
        existing.karbon_status = (
            _field(item, "WorkStatus", "Status", "PrimaryStatus") or existing.karbon_status
        )
        if not existing.scope_is_pinned:
            existing.in_scope = bool(matched)
            existing.matched_pattern = matched
        updated += 1

    db.commit()
    logger.info(
        "Karbon discovery: %d listed, %d new, %d refreshed", len(items), created, updated
    )
    return {"listed": len(items), "created": created, "updated": updated}


def sync_work_item(db: Session, work_item: WorkItem, client: KarbonClient | None = None) -> int:
    """Ingest any documents on this work item that we do not already hold.

    Returns the number newly ingested.
    """
    settings = get_settings()
    client = client or KarbonClient()
    store = get_document_store()

    documents = client.list_work_item_documents(work_item.karbon_key)
    ingested = 0

    for entry in documents:
        karbon_document_id = _field(entry, "DocumentKey", "Id", "DocumentId", "FileId")
        filename = _field(entry, "FileName", "Name", "Title", default="untitled")

        if karbon_document_id and db.scalar(
            select(Document).where(
                Document.karbon_document_id == karbon_document_id,
                Document.is_deleted.is_(False),
            )
        ):
            continue  # already held

        download_path = _field(entry, "DownloadUrl", "Url", "ContentUrl", "Href")
        if not download_path:
            logger.warning(
                "Karbon document %s on %s has no download URL; skipping",
                karbon_document_id or filename,
                work_item.karbon_key,
            )
            continue

        data = client.download_document(download_path)
        if not data:
            continue

        try:
            content_type = check_content_type(_field(entry, "ContentType", "MimeType"))
            check_content(data, content_type)
            if len(data) > settings.max_document_size_bytes:
                raise DocumentTooLarge(
                    f"File exceeds the {settings.max_document_size_mb} MB limit."
                )
        except (UnsupportedContentType, DocumentTooLarge, RejectedContent) as exc:
            write_audit_event(
                db,
                action=AuditAction.DOCUMENT_REJECTED,
                actor_email="system",
                target_type="work_item",
                target_id=work_item.karbon_key,
                summary=f"Rejected Karbon document {filename!r}",
                detail={"reason": str(exc)},
            )
            continue

        import hashlib

        sha256 = hashlib.sha256(data).hexdigest()

        # Content-addressed, so a file already held under a different Karbon id is not
        # stored twice — only a new metadata row is created.
        key = build_key(
            sha256,
            client_ref=work_item.client_ref,
            work_item_ref=work_item.karbon_key,
            filename=filename,
        )
        try:
            store.put(data, key, content_type)
        except StorageError as exc:
            logger.error("Could not store Karbon document %s: %s", filename, exc)
            continue

        document = Document(
            sha256=sha256,
            storage_key=key,
            filename=filename[:400],
            content_type=content_type,
            size_bytes=len(data),
            source=DocumentSource.KARBON,
            kind=DocumentKind.CURRENT_YEAR_SOURCE,
            client_ref=work_item.client_ref,
            work_item_ref=work_item.karbon_key,
            karbon_document_id=karbon_document_id,
        )
        db.add(document)
        db.flush()
        ingested += 1

        write_audit_event(
            db,
            action=AuditAction.DOCUMENT_RECEIVED,
            actor_email="system",
            target_type="document",
            target_id=document.id,
            summary=f"Ingested {filename!r} from Karbon work item {work_item.karbon_key}",
            detail={
                "sha256": sha256,
                "size_bytes": len(data),
                "content_type": content_type,
                "source": "karbon",
            },
        )

    work_item.sync_state = SyncState.OK
    work_item.last_synced_at = datetime.now(UTC)
    work_item.last_sync_error = ""
    work_item.documents_ingested += ingested

    if ingested:
        write_audit_event(
            db,
            action=AuditAction.WORK_ITEM_SYNCED,
            actor_email="system",
            target_type="work_item",
            target_id=work_item.karbon_key,
            summary=f"Ingested {ingested} document(s) from {work_item.title!r}",
            detail={"ingested": ingested, "seen": len(documents)},
        )
    db.flush()
    return ingested


def sync_all(db: Session, client: KarbonClient | None = None) -> dict[str, int]:
    """Discover work items, then sync each in-scope one.

    One work item's failure is recorded against that work item and does not stop the rest —
    a single client's broken attachment must not halt the firm's whole pipeline.
    """
    client = client or KarbonClient()
    if not client.configured:
        logger.info("Karbon is not configured; skipping sync.")
        return {"skipped": 1, "synced": 0, "failed": 0, "documents": 0}

    try:
        discover_work_items(db, client)
    except KarbonError as exc:
        logger.error("Karbon discovery failed: %s", exc)
        return {"skipped": 0, "synced": 0, "failed": 1, "documents": 0, "error": str(exc)}

    work_items = db.scalars(select(WorkItem).where(WorkItem.in_scope.is_(True))).all()
    synced = failed = documents = 0

    for work_item in work_items:
        try:
            documents += sync_work_item(db, work_item, client)
            synced += 1
            db.commit()
        except Exception as exc:  # noqa: BLE001 - isolate each work item
            db.rollback()
            logger.exception("Sync failed for work item %s", work_item.karbon_key)
            work_item.sync_state = SyncState.FAILED
            work_item.last_sync_error = str(exc)[:2000]
            work_item.last_synced_at = datetime.now(UTC)
            write_audit_event(
                db,
                action=AuditAction.WORK_ITEM_SYNC_FAILED,
                actor_email="system",
                target_type="work_item",
                target_id=work_item.karbon_key,
                summary=f"Sync failed for {work_item.title!r}",
                detail={"error": str(exc)[:500]},
            )
            db.commit()
            failed += 1

    logger.info(
        "Karbon sync complete: %d synced, %d failed, %d documents ingested",
        synced,
        failed,
        documents,
    )
    return {"skipped": 0, "synced": synced, "failed": failed, "documents": documents}
