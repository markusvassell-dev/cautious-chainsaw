"""Generated Excel packages and their return to Karbon (Phase 5).

The upload endpoint is the only one in this application that sends anything outside the
firm, so it is reviewer-gated, re-validated at the moment of the call, and audited whether
it succeeds or fails.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.core.deps import require_reviewer, require_staff
from app.core.http import content_disposition
from app.db import get_db
from app.models.audit import AuditAction
from app.models.output import OutputPackage
from app.models.run import BookkeepingRun
from app.models.user import User
from app.output.workbook import XLSX_CONTENT_TYPE
from app.schemas import OutputDecisionRequest, OutputGenerateRequest, OutputPackageRead
from app.services.outputs import (
    OutputError,
    decide,
    generate_package,
    upload_package,
    upload_reasons_to_refuse,
)
from app.storage import get_document_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/outputs", tags=["outputs"])


def _package_or_404(db: Session, package_id: int) -> OutputPackage:
    package = db.get(OutputPackage, package_id)
    if package is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Package not found")
    return package


@router.get("", response_model=list[OutputPackageRead])
def list_packages(
    run_id: int | None = None,
    work_item_ref: str = "",
    limit: int = 100,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[OutputPackageRead]:
    query = select(OutputPackage).order_by(OutputPackage.generated_at.desc())
    if run_id is not None:
        query = query.where(OutputPackage.run_id == run_id)
    if work_item_ref:
        query = query.where(OutputPackage.work_item_ref == work_item_ref)

    packages = db.scalars(query.limit(min(limit, 500))).all()
    return [
        OutputPackageRead.from_model(package, upload_reasons_to_refuse(db, package))
        for package in packages
    ]


@router.get("/{package_id}", response_model=OutputPackageRead)
def get_package(
    package_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> OutputPackageRead:
    package = _package_or_404(db, package_id)
    return OutputPackageRead.from_model(package, upload_reasons_to_refuse(db, package))


@router.post("", response_model=OutputPackageRead, status_code=status.HTTP_201_CREATED)
def generate(
    payload: OutputGenerateRequest,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> OutputPackageRead:
    """Build the workbook for a finished run.

    Generating is always allowed for a finished run, including one that fails validation —
    the workbook is how a reviewer sees *why* it fails. Upload is what the gate stops.
    """
    run = db.get(BookkeepingRun, payload.run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")

    try:
        # `generate_package` writes the OUTPUT_GENERATED event itself, so the worker path
        # and this one leave the same trail. Writing a second one here would double every
        # dashboard-driven generation in the audit history for no extra information.
        package = generate_package(db, run, actor=reviewer)
    except OutputError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    db.commit()
    return OutputPackageRead.from_model(package, upload_reasons_to_refuse(db, package))


@router.get("/{package_id}/content")
def download(
    package_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
) -> StreamingResponse:
    """Download the workbook. Audited, like any other document read."""
    package = _package_or_404(db, package_id)
    if package.document is None or package.document.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="The stored workbook has been deleted. Regenerate the package.",
        )

    try:
        handle = get_document_store().open(package.document.storage_key)
    except Exception as exc:  # noqa: BLE001 - any storage failure is a missing file
        logger.warning("Could not open package %s: %s", package_id, exc)
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="The stored workbook could not be read.",
        ) from exc

    write_audit_event(
        db,
        action=AuditAction.DOCUMENT_READ,
        actor=user,
        target_type="output_package",
        target_id=package.id,
        summary=f"{user.email} downloaded {package.filename!r}",
        detail={"run_id": package.run_id},
        request=request,
    )
    db.commit()

    return StreamingResponse(
        handle,
        media_type=XLSX_CONTENT_TYPE,
        headers={"Content-Disposition": content_disposition(package.filename)},
    )


@router.post("/{package_id}/decision", response_model=OutputPackageRead)
def decide_package(
    package_id: int,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
    payload: OutputDecisionRequest = Body(...),
) -> OutputPackageRead:
    """Approve or reject a generated package."""
    package = _package_or_404(db, package_id)
    try:
        decide(db, package, approve=payload.approve, actor=reviewer, note=payload.note)
    except OutputError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    db.commit()
    return OutputPackageRead.from_model(package, upload_reasons_to_refuse(db, package))


@router.post("/{package_id}/upload", response_model=OutputPackageRead)
def upload(
    package_id: int,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> OutputPackageRead:
    """Send the package to the work item's Documents tab.

    This is the only endpoint in the application that writes anything a client can see.
    The gate runs again inside `upload_package`, whatever this request thought was true.
    """
    package = _package_or_404(db, package_id)
    try:
        upload_package(db, package, actor=reviewer)
    except OutputError as exc:
        # The failure state is on the package and the trail already; commit so it is not
        # rolled back with the exception, then report.
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    db.commit()
    return OutputPackageRead.from_model(package, upload_reasons_to_refuse(db, package))
