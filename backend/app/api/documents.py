"""Document upload, retrieval and deletion."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.audit import write_audit_event
from app.core.deps import require_admin, require_reviewer, require_staff
from app.core.http import content_disposition
from app.db import get_db
from app.models.audit import AuditAction
from app.models.document import Document, DocumentKind, DocumentSource
from app.models.user import User
from app.schemas import DocumentDeleteRequest, DocumentRead, StorageUsageRead
from app.storage import (
    DocumentTooLarge,
    RejectedContent,
    StorageError,
    UnsupportedContentType,
    build_key,
    check_content,
    check_content_type,
    get_document_store,
    hash_stream,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/documents", tags=["documents"])
storage_router = APIRouter(prefix="/api/storage", tags=["documents"])


def _get_live_document(db: Session, document_id: int) -> Document:
    document = db.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    if document.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This document was deleted. The audit record of the deletion remains.",
        )
    return document


@router.post("", response_model=DocumentRead, status_code=status.HTTP_201_CREATED)
def upload_document(
    request: Request,
    file: UploadFile = File(...),
    client_ref: str = Form(...),
    work_item_ref: str = Form(default=""),
    kind: DocumentKind = Form(default=DocumentKind.CURRENT_YEAR_SOURCE),
    tax_year: str = Form(default=""),
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
) -> Document:
    """Store a client document.

    Identical bytes are stored once — clients re-send the same statement constantly, so
    a repeat upload returns the existing record rather than creating a duplicate.
    """
    settings = get_settings()

    try:
        content_type = check_content_type(file.content_type or "")
        sha256, size, data = hash_stream(file.file, settings.max_document_size_bytes)
        # After reading, not before: the declared type is a claim, and checking the claim
        # requires the bytes it is a claim about.
        check_content(data, content_type)
    except (DocumentTooLarge, UnsupportedContentType, RejectedContent) as exc:
        write_audit_event(
            db,
            action=AuditAction.DOCUMENT_REJECTED,
            actor=user,
            target_type="document",
            target_id=file.filename or "",
            summary=f"Rejected upload {file.filename!r}",
            detail={"reason": str(exc)},
            request=request,
            commit=True,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if size == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The file is empty.")

    existing = db.scalar(
        select(Document).where(
            Document.sha256 == sha256,
            Document.work_item_ref == work_item_ref,
            Document.is_deleted.is_(False),
        )
    )
    if existing is not None:
        return existing

    key = build_key(
        sha256, client_ref=client_ref, work_item_ref=work_item_ref, filename=file.filename or ""
    )
    try:
        get_document_store().put(data, key, content_type)
    except StorageError as exc:
        logger.exception("Failed to store an uploaded document")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Could not store the document: {exc}",
        ) from exc

    document = Document(
        sha256=sha256,
        storage_key=key,
        filename=(file.filename or "untitled")[:400],
        content_type=content_type,
        size_bytes=size,
        source=DocumentSource.MANUAL_UPLOAD,
        kind=kind,
        client_ref=client_ref,
        work_item_ref=work_item_ref,
        tax_year=tax_year,
        uploaded_by_id=user.id,
    )
    db.add(document)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.DOCUMENT_RECEIVED,
        actor=user,
        target_type="document",
        target_id=document.id,
        summary=f"Received {document.filename!r} for {client_ref}",
        # Metadata only. The document's contents never enter the audit log.
        detail={
            "sha256": sha256,
            "size_bytes": size,
            "content_type": content_type,
            "work_item_ref": work_item_ref,
            "kind": kind.value,
        },
        request=request,
    )
    db.commit()
    return document


@router.get("", response_model=list[DocumentRead])
def list_documents(
    client_ref: str | None = None,
    work_item_ref: str | None = None,
    include_deleted: bool = False,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[Document]:
    query = select(Document).order_by(Document.received_at.desc())
    if client_ref:
        query = query.where(Document.client_ref == client_ref)
    if work_item_ref:
        query = query.where(Document.work_item_ref == work_item_ref)
    if not include_deleted:
        query = query.where(Document.is_deleted.is_(False))
    return list(db.scalars(query.limit(min(limit, 500)).offset(offset)))


@router.get("/{document_id}/content")
def download_document(
    document_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
) -> StreamingResponse:
    """Stream a document back. Every read is audited (spec item 5)."""
    document = _get_live_document(db, document_id)

    try:
        stream = get_document_store().open(document.storage_key)
    except StorageError as exc:
        logger.error("Document %s is recorded but missing from storage", document_id)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"The stored file is missing: {exc}",
        ) from exc

    write_audit_event(
        db,
        action=AuditAction.DOCUMENT_READ,
        actor=user,
        target_type="document",
        target_id=document.id,
        summary=f"{user.email} downloaded {document.filename!r}",
        request=request,
        commit=True,
    )

    return StreamingResponse(
        stream,
        media_type=document.content_type,
        headers={"Content-Disposition": content_disposition(document.filename)},
    )


@router.delete("/{document_id}", response_model=DocumentRead)
def delete_document(
    document_id: int,
    payload: DocumentDeleteRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> Document:
    """Purge the bytes, keep the record that it happened.

    Spec item 12: deletion removes stored raw source files while keeping a minimal audit
    record that deletion occurred. So the object is removed from storage and the row
    becomes a tombstone — hash, size and reason survive, content does not.
    """
    document = _get_live_document(db, document_id)

    try:
        purged = get_document_store().delete(document.storage_key)
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Could not remove the stored file: {exc}",
        ) from exc

    document.is_deleted = True
    document.deleted_at = datetime.now(UTC)
    document.deleted_by_id = admin.id
    document.deletion_reason = payload.reason

    write_audit_event(
        db,
        action=AuditAction.DOCUMENT_DELETED,
        actor=admin,
        target_type="document",
        target_id=document.id,
        summary=f"Deleted {document.filename!r} ({payload.reason})",
        detail={
            "sha256": document.sha256,
            "size_bytes": document.size_bytes,
            "bytes_purged": purged,
            "reason": payload.reason,
        },
        request=request,
    )
    db.commit()
    return document


@storage_router.get("/usage", response_model=StorageUsageRead)
def storage_usage(
    db: Session = Depends(get_db),
    _: User = Depends(require_reviewer),
) -> StorageUsageRead:
    """Capacity against the configured target, so headroom is visible before it runs out."""
    settings = get_settings()
    store = get_document_store()

    try:
        usage = store.usage()
        backend, object_count, total_bytes = usage.backend, usage.object_count, usage.total_bytes
        detail = ""
    except StorageError as exc:
        backend, object_count, total_bytes = store.name, 0, 0
        detail = str(exc)

    live_documents = (
        db.scalar(select(func.count(Document.id)).where(Document.is_deleted.is_(False))) or 0
    )
    deleted_documents = (
        db.scalar(select(func.count(Document.id)).where(Document.is_deleted.is_(True))) or 0
    )

    target = settings.document_capacity_target
    return StorageUsageRead(
        backend=backend,
        object_count=object_count,
        total_bytes=total_bytes,
        total_megabytes=round(total_bytes / (1024 * 1024), 2),
        live_documents=live_documents,
        deleted_documents=deleted_documents,
        capacity_target=target,
        percent_of_target=round(100 * live_documents / target, 1) if target else 0.0,
        detail=detail,
    )
