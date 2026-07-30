"""Client settings and prior-year baselines (Phase 3)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.core.deps import require_reviewer, require_staff
from app.db import get_db
from app.extraction import extract_document
from app.integrations.karbon.client import KarbonClient
from app.models.audit import AuditAction
from app.models.client import Client
from app.models.document import Document
from app.models.prior_year import PackageSource, PriorYearDocument, PriorYearPackage
from app.models.user import User
from app.schemas import (
    BaselineSelection,
    ClientRead,
    ClientUpdate,
    EffectiveSettingsRead,
    PriorYearDocumentRead,
    PriorYearDocumentsRequest,
    PriorYearPackageCreate,
    PriorYearPackageRead,
    PriorYearPinRequest,
)
from app.services.clients import effective_settings
from app.services.prior_year import (
    add_document,
    discover_packages,
    list_packages,
    package_readiness,
    pin_package,
    select_baseline,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/clients", tags=["clients"])
packages_router = APIRouter(prefix="/api/prior-year", tags=["prior year"])


def _client_or_404(db: Session, client_ref: str) -> Client:
    client = db.scalar(select(Client).where(Client.client_ref == client_ref))
    if client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    return client


def _package_or_404(db: Session, package_id: int) -> PriorYearPackage:
    package = db.get(PriorYearPackage, package_id)
    if package is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Prior-year package not found"
        )
    return package


@router.get("", response_model=list[ClientRead])
def list_clients(
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[Client]:
    return list(db.scalars(select(Client).order_by(Client.name).limit(1000)))


@router.get("/{client_ref}", response_model=ClientRead)
def get_client(
    client_ref: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> Client:
    return _client_or_404(db, client_ref)


@router.get("/{client_ref}/effective-settings", response_model=EffectiveSettingsRead)
def get_effective_settings(
    client_ref: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> EffectiveSettingsRead:
    """What this client's settings actually resolve to, and where each value came from."""
    resolved = effective_settings(db, client_ref)
    return EffectiveSettingsRead(
        review_mode=resolved.review_mode,
        review_mode_source=resolved.review_mode_source,
        confidence_threshold=float(resolved.confidence_threshold),
        confidence_threshold_source=resolved.confidence_threshold_source,
        automation_paused=resolved.automation_paused,
        paused_reason=resolved.paused_reason,
    )


@router.patch("/{client_ref}", response_model=ClientRead)
def update_client(
    client_ref: str,
    payload: ClientUpdate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> Client:
    """Edit client settings.

    Only fields actually present in the request body are touched. That is what makes
    clearing an override possible: sending `{"review_mode": null}` means "inherit", while
    omitting the field entirely means "leave it alone". Collapsing those two would make
    an override impossible to remove.
    """
    client = _client_or_404(db, client_ref)
    changes = payload.model_dump(exclude_unset=True)

    for field, value in changes.items():
        setattr(client, field, value)

    write_audit_event(
        db,
        action=AuditAction.CLIENT_SETTINGS_UPDATED,
        actor=reviewer,
        target_type="client",
        target_id=client.client_ref,
        summary=f"Updated settings for {client.name or client.client_ref}",
        # Field names only. What a client's fiscal year end is does not belong in a log
        # that gets exported (spec item 9).
        detail={"fields": sorted(changes)},
        request=request,
    )
    db.commit()
    return client


# --- Prior-year packages --------------------------------------------------


@router.get("/{client_ref}/prior-year", response_model=list[PriorYearPackageRead])
def client_packages(
    client_ref: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[PriorYearPackageRead]:
    return [PriorYearPackageRead.from_model(p) for p in list_packages(db, client_ref)]


@router.get("/{client_ref}/baseline", response_model=BaselineSelection)
def client_baseline(
    client_ref: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> BaselineSelection:
    """Which package a run would use right now, why, and whether it is actually usable."""
    package, reason = select_baseline(db, client_ref)
    return BaselineSelection(
        package=PriorYearPackageRead.from_model(package) if package else None,
        reason=reason,
        readiness=package_readiness(db, package) if package else {},
    )


@router.post("/{client_ref}/prior-year/discover", response_model=list[PriorYearPackageRead])
def discover(
    client_ref: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_reviewer),
) -> list[PriorYearPackageRead]:
    """Search Karbon for this client's completed prior-year work (spec item 5)."""
    packages = discover_packages(db, client_ref, karbon=KarbonClient())
    return [PriorYearPackageRead.from_model(p) for p in packages]


@packages_router.post(
    "", response_model=PriorYearPackageRead, status_code=status.HTTP_201_CREATED
)
def create_package(
    payload: PriorYearPackageCreate,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> PriorYearPackageRead:
    """Assemble a baseline by hand from documents already in the system.

    No document type is required — spec item 1 forbids demanding a trial balance, and by
    extension demanding anything in particular.
    """
    package = PriorYearPackage(
        client_ref=payload.client_ref,
        label=payload.label or f"Prior-year package for {payload.client_ref}",
        tax_year=payload.tax_year,
        source=PackageSource.MANUAL_UPLOAD,
        notes=payload.notes,
        created_by_id=reviewer.id,
    )
    db.add(package)
    db.flush()

    for document_id in payload.document_ids:
        document = db.get(Document, document_id)
        if document is None or document.is_deleted:
            continue
        add_document(db, package, document, role="manual", actor=reviewer)

    write_audit_event(
        db,
        action=AuditAction.PRIOR_YEAR_DISCOVERED,
        actor=reviewer,
        target_type="prior_year_package",
        target_id=package.id,
        summary=f"Created prior-year package {package.label!r} for {package.client_ref}",
        detail={"documents": len(package.documents), "source": "manual_upload"},
        request=request,
    )
    db.commit()
    return PriorYearPackageRead.from_model(package)


@packages_router.get("/{package_id}", response_model=PriorYearPackageRead)
def get_package(
    package_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> PriorYearPackageRead:
    return PriorYearPackageRead.from_model(_package_or_404(db, package_id))


@packages_router.get("/{package_id}/documents", response_model=list[PriorYearDocumentRead])
def package_documents(
    package_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[PriorYearDocumentRead]:
    """The package contents, each with whether it can actually be read.

    Readability is reported here rather than only at run time so a reviewer choosing a
    baseline learns that three of its four files are scans *before* committing a run to it.
    """
    package = _package_or_404(db, package_id)
    out: list[PriorYearDocumentRead] = []
    for membership in package.documents:
        document = membership.document
        if document is None:
            continue
        content = extract_document(document)
        out.append(
            PriorYearDocumentRead(
                document_id=document.id,
                filename=document.filename,
                content_type=document.content_type,
                size_bytes=document.size_bytes,
                role=membership.role,
                readable=content.readable,
                reason=content.reason,
            )
        )
    return out


@packages_router.post("/{package_id}/documents", response_model=PriorYearPackageRead)
def add_package_documents(
    package_id: int,
    payload: PriorYearDocumentsRequest,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> PriorYearPackageRead:
    package = _package_or_404(db, package_id)
    added = 0
    for document_id in payload.document_ids:
        document = db.get(Document, document_id)
        if document is None or document.is_deleted:
            continue
        if add_document(db, package, document, role=payload.role, actor=reviewer):
            added += 1
    if not added:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No new documents were added. They may already be in this package.",
        )
    db.commit()
    return PriorYearPackageRead.from_model(package)


@packages_router.delete(
    "/{package_id}/documents/{document_id}", response_model=PriorYearPackageRead
)
def remove_package_document(
    package_id: int,
    document_id: int,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> PriorYearPackageRead:
    """Remove a document from a package.

    The document itself is untouched — this only says it is not part of this baseline.
    Deleting the bytes is a separate, admin-only action with its own tombstone.
    """
    package = _package_or_404(db, package_id)
    membership = db.scalar(
        select(PriorYearDocument).where(
            PriorYearDocument.package_id == package_id,
            PriorYearDocument.document_id == document_id,
        )
    )
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="That document is not in this package"
        )

    db.delete(membership)
    write_audit_event(
        db,
        action=AuditAction.PRIOR_YEAR_DOCUMENT_REMOVED,
        actor=reviewer,
        target_type="prior_year_package",
        target_id=package.id,
        summary=f"Removed a document from prior-year package {package.label!r}",
        detail={"document_id": document_id},
    )
    db.commit()
    db.refresh(package)
    return PriorYearPackageRead.from_model(package)


@packages_router.post("/{package_id}/pin", response_model=PriorYearPackageRead)
def set_pin(
    package_id: int,
    payload: PriorYearPinRequest,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> PriorYearPackageRead:
    """Pin or unpin. A pin overrides recency for every future run (spec item 5)."""
    package = pin_package(db, _package_or_404(db, package_id), reviewer, pinned=payload.pinned)
    db.commit()
    return PriorYearPackageRead.from_model(package)


@packages_router.get("/{package_id}/readiness")
def readiness(
    package_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> dict:
    return package_readiness(db, _package_or_404(db, package_id))
