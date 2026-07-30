"""Karbon work items in scope for automated bookkeeping."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.core.deps import require_reviewer, require_staff
from app.db import get_db
from app.integrations.karbon.client import KarbonClient, KarbonError
from app.models.audit import AuditAction
from app.models.document import Document
from app.models.user import User
from app.models.work_item import WorkItem
from app.schemas import (
    DocumentRead,
    SyncResult,
    WorkItemRead,
    WorkItemReviewModeUpdate,
    WorkItemScopeUpdate,
)
from app.services.karbon_sync import sync_all, sync_work_item

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/work-items", tags=["work items"])


def _get_or_404(db: Session, work_item_id: int) -> WorkItem:
    work_item = db.get(WorkItem, work_item_id)
    if work_item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Work item not found")
    return work_item


@router.get("", response_model=list[WorkItemRead])
def list_work_items(
    in_scope_only: bool = True,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[WorkItem]:
    query = select(WorkItem).order_by(WorkItem.title)
    if in_scope_only:
        query = query.where(WorkItem.in_scope.is_(True))
    return list(db.scalars(query.limit(500)))


@router.get("/{work_item_id}", response_model=WorkItemRead)
def get_work_item(
    work_item_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> WorkItem:
    return _get_or_404(db, work_item_id)


@router.get("/{work_item_id}/documents", response_model=list[DocumentRead])
def work_item_documents(
    work_item_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[Document]:
    work_item = _get_or_404(db, work_item_id)
    return list(
        db.scalars(
            select(Document)
            .where(
                Document.work_item_ref == work_item.karbon_key,
                Document.is_deleted.is_(False),
            )
            .order_by(Document.received_at.desc())
        )
    )


@router.patch("/{work_item_id}/scope", response_model=WorkItemRead)
def set_scope(
    work_item_id: int,
    payload: WorkItemScopeUpdate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> WorkItem:
    """Include or exclude a work item by hand.

    Pinning stops the next discovery run from re-deciding from the title patterns, so a
    deliberate choice is not quietly reverted.
    """
    work_item = _get_or_404(db, work_item_id)
    work_item.in_scope = payload.in_scope
    work_item.scope_is_pinned = payload.pin

    write_audit_event(
        db,
        action=AuditAction.WORK_ITEM_SYNCED,
        actor=reviewer,
        target_type="work_item",
        target_id=work_item.karbon_key,
        summary=(
            f"{'Included' if payload.in_scope else 'Excluded'} {work_item.title!r} "
            f"{'(pinned)' if payload.pin else ''}"
        ).strip(),
        detail={"in_scope": payload.in_scope, "pinned": payload.pin},
        request=request,
    )
    db.commit()
    return work_item


@router.patch("/{work_item_id}/review-mode", response_model=WorkItemRead)
def set_review_mode(
    work_item_id: int,
    payload: WorkItemReviewModeUpdate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> WorkItem:
    """Override the review mode for this engagement alone (spec item 3).

    Null clears it, so the client's setting applies again — the same "null means inherit"
    rule the client settings use, for the same reason: without it an override could be set
    but never removed.
    """
    work_item = _get_or_404(db, work_item_id)
    work_item.review_mode = payload.review_mode

    write_audit_event(
        db,
        action=AuditAction.CLIENT_SETTINGS_UPDATED,
        actor=reviewer,
        target_type="work_item",
        target_id=work_item.karbon_key,
        summary=(
            f"Set the review mode for {work_item.title!r} to "
            f"{payload.review_mode.value if payload.review_mode else 'inherit'}"
        ),
        detail={"review_mode": payload.review_mode.value if payload.review_mode else None},
        request=request,
    )
    db.commit()
    return work_item


@router.post("/sync", response_model=SyncResult)
def trigger_sync(
    db: Session = Depends(get_db),
    _: User = Depends(require_reviewer),
) -> SyncResult:
    """Run discovery and document ingestion now, rather than waiting for the poll."""
    result = sync_all(db)
    known = SyncResult.model_fields
    return SyncResult(**{key: value for key, value in result.items() if key in known})


@router.post("/{work_item_id}/sync", response_model=WorkItemRead)
def sync_one(
    work_item_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_reviewer),
) -> WorkItem:
    """Re-sync a single work item — useful after fixing whatever made it fail."""
    work_item = _get_or_404(db, work_item_id)
    client = KarbonClient()
    if not client.configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Karbon credentials are not configured.",
        )
    try:
        sync_work_item(db, work_item, client)
        db.commit()
    except KarbonError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
        ) from exc
    return work_item
