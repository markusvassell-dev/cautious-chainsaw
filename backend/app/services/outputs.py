"""Generating the completed package and returning it to Karbon.

Upload is the only thing this system does that a client can see. Everything else stays
inside the firm; this writes a file into the client's Karbon record. So the rules here are
stricter than anywhere else in the codebase, and all three are enforced in one function
rather than trusted to callers.

**The gate is re-evaluated immediately before upload.** Not read from the run, not read
from the package's stored verdict — recomputed. Flags get resolved and entries get
reviewed between a run finishing and someone pressing upload, and a stale verdict is
wrong in both directions: it would refuse work that had been fixed and pass work whose
problems appeared afterwards.

**A human must have approved it, unless the review mode says otherwise.** Auto-upload is a
statement about clean runs. It is not permission to upload a package the system itself
flagged, which is why a blocking flag overrides the review mode rather than being weighed
against it.

**Upload happens once.** A package already uploaded is not uploaded again. Two copies of a
bookkeeping package in a client's file is a mess someone has to explain, and "the button
was pressed twice" is not an explanation anyone wants to give.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.integrations.karbon.client import (
    KarbonClient,
    KarbonError,
    KarbonUploadUnsupported,
)
from app.models.audit import AuditAction
from app.models.client import ReviewMode
from app.models.document import Document, DocumentKind, DocumentSource
from app.models.output import OutputPackage, OutputState, UploadState
from app.models.run import BookkeepingRun, RunStatus
from app.models.user import User
from app.output.workbook import XLSX_CONTENT_TYPE, build_workbook
from app.services.validation import evaluate_run
from app.storage import StorageError, build_key, get_document_store

logger = logging.getLogger(__name__)

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


class OutputError(RuntimeError):
    """Generation or upload could not proceed. The message is shown to the operator."""


def _filename_for(run: BookkeepingRun) -> str:
    """A name a person can recognise in a Documents tab full of client files."""
    client = _UNSAFE.sub("-", (run.client_name or run.client_ref or "client")).strip("-")
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
    return f"{client}-bookkeeping-run{run.id}-{stamp}.xlsx"[:200]


def generate_package(
    db: Session, run: BookkeepingRun, *, actor: User | None = None
) -> OutputPackage:
    """Build the workbook for a run and store it as a document.

    Regenerating is allowed and supersedes the previous package rather than replacing it.
    A superseded package keeps its row: if the earlier one was uploaded, the record that it
    went to the client has to survive the existence of a newer one.
    """
    if run.status in {RunStatus.QUEUED, RunStatus.RUNNING}:
        raise OutputError("This run has not finished yet.")
    if run.status is RunStatus.FAILED:
        raise OutputError("This run failed, so there is nothing to package.")

    validation = evaluate_run(db, run)
    data = build_workbook(db, run, validation)
    sha256 = hashlib.sha256(data).hexdigest()
    filename = _filename_for(run)

    key = build_key(
        sha256,
        client_ref=run.client_ref,
        work_item_ref=run.work_item_ref,
        filename=filename,
    )
    try:
        get_document_store().put(data, key, XLSX_CONTENT_TYPE)
    except StorageError as exc:
        raise OutputError(f"The workbook could not be stored: {exc}") from exc

    document = Document(
        sha256=sha256,
        storage_key=key,
        filename=filename,
        content_type=XLSX_CONTENT_TYPE,
        size_bytes=len(data),
        source=DocumentSource.GENERATED,
        kind=DocumentKind.GENERATED_OUTPUT,
        client_ref=run.client_ref,
        work_item_ref=run.work_item_ref,
        uploaded_by_id=actor.id if actor else None,
    )
    db.add(document)
    db.flush()

    # Earlier packages for this run are marked superseded, except any that actually went
    # to Karbon — that one is a historical fact about the client's file, not a draft.
    for previous in db.scalars(
        select(OutputPackage).where(
            OutputPackage.run_id == run.id,
            OutputPackage.state != OutputState.SUPERSEDED,
        )
    ):
        if previous.upload_state is not UploadState.UPLOADED:
            previous.state = OutputState.SUPERSEDED

    package = OutputPackage(
        run_id=run.id,
        work_item_ref=run.work_item_ref,
        client_ref=run.client_ref,
        client_name=run.client_name,
        document_id=document.id,
        filename=filename,
        size_bytes=len(data),
        sha256=sha256,
        state=OutputState.GENERATED,
        validation=validation,
        validation_passed=bool(validation.get("passed")),
        generated_by_id=actor.id if actor else None,
    )
    db.add(package)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.OUTPUT_GENERATED,
        actor=actor,
        actor_email="" if actor else "system",
        target_type="output_package",
        target_id=package.id,
        summary=f"Generated the bookkeeping package for run {run.id}",
        detail={
            "run_id": run.id,
            "work_item_ref": run.work_item_ref,
            "filename": filename,
            "size_bytes": len(data),
            "sha256": sha256,
            "validation_passed": package.validation_passed,
        },
    )
    return package


def decide(
    db: Session, package: OutputPackage, *, approve: bool, actor: User, note: str = ""
) -> OutputPackage:
    """Approve or reject a generated package.

    Approving one whose validation currently fails is refused. The alternative — letting a
    reviewer wave through a package the gate rejected — would make the gate advisory, and a
    gate nobody has to satisfy is decoration.
    """
    if package.state is OutputState.SUPERSEDED:
        raise OutputError("This package has been superseded by a newer one.")
    if package.is_uploaded:
        raise OutputError("This package has already been uploaded to Karbon.")

    if approve:
        current = evaluate_run(db, package.run)
        package.validation = current
        package.validation_passed = bool(current.get("passed"))
        if not package.validation_passed:
            failed = [
                check["check"] for check in current.get("checks", []) if not check.get("passed")
            ]
            raise OutputError(
                "Validation does not currently pass, so this package cannot be approved. "
                "Outstanding: " + "; ".join(failed)
            )

    package.state = OutputState.APPROVED if approve else OutputState.REJECTED
    package.decided_at = datetime.now(UTC)
    package.decided_by_id = actor.id
    package.decision_note = note[:2000]

    write_audit_event(
        db,
        action=AuditAction.OUTPUT_APPROVED if approve else AuditAction.OUTPUT_REJECTED,
        actor=actor,
        target_type="output_package",
        target_id=package.id,
        summary=(
            f"{actor.email} {'approved' if approve else 'rejected'} the package for "
            f"run {package.run_id}"
        ),
        detail={"run_id": package.run_id, "note": note[:500]},
    )
    db.flush()
    return package


def upload_reasons_to_refuse(db: Session, package: OutputPackage) -> list[str]:
    """Every reason this package must not go to Karbon right now.

    Returns a list rather than raising on the first problem, so an operator sees everything
    they have to fix instead of discovering it one round trip at a time.
    """
    reasons: list[str] = []

    if package.is_uploaded:
        reasons.append("It has already been uploaded.")
    if package.state is OutputState.SUPERSEDED:
        reasons.append("It has been superseded by a newer package.")
    if package.state is OutputState.REJECTED:
        reasons.append("A reviewer rejected it.")

    current = evaluate_run(db, package.run)
    if not current.get("passed"):
        failed = [
            check["check"] for check in current.get("checks", []) if not check.get("passed")
        ]
        reasons.append("Validation does not pass: " + "; ".join(failed))

    # Approval is required unless the effective review mode is auto-upload. Imported here
    # because app.services.clients imports models this module also imports.
    from app.models.work_item import WorkItem
    from app.services.clients import effective_settings
    from app.services.settings import automation_paused as firm_automation_paused

    if firm_automation_paused(db):
        reasons.append("Automation is paused firm-wide.")

    work_item = db.scalar(
        select(WorkItem).where(WorkItem.karbon_key == package.work_item_ref)
    )
    resolved = effective_settings(db, package.client_ref, work_item)

    if resolved.automation_paused:
        reasons.append(f"Automation is paused for this client. {resolved.paused_reason}".strip())

    if resolved.review_mode is not ReviewMode.AUTO_UPLOAD and package.state is not (
        OutputState.APPROVED
    ):
        reasons.append(
            f"The review mode is “{resolved.review_mode.value}”, so a reviewer must approve "
            "it before it is uploaded."
        )

    return reasons


def upload_package(
    db: Session,
    package: OutputPackage,
    *,
    actor: User | None = None,
    karbon: KarbonClient | None = None,
) -> OutputPackage:
    """Send an approved, validated package to the work item's Documents tab.

    The gate is re-checked here, at the last possible moment, whatever any caller already
    believed.
    """
    reasons = upload_reasons_to_refuse(db, package)
    if reasons:
        raise OutputError(" ".join(reasons))

    karbon = karbon or KarbonClient()
    if not karbon.configured:
        raise OutputError("Karbon credentials are not configured, so nothing can be uploaded.")

    if package.document is None or package.document.is_deleted:
        raise OutputError("The stored workbook is gone. Regenerate the package first.")

    try:
        with get_document_store().open(package.document.storage_key) as handle:
            data = handle.read()
    except Exception as exc:  # noqa: BLE001 - any storage failure blocks the upload
        raise OutputError(f"The stored workbook could not be read: {exc}") from exc

    # Verify the bytes are the bytes we recorded. This is the last moment before something
    # leaves the firm, and the hash is on the row precisely so it can be checked here.
    actual = hashlib.sha256(data).hexdigest()
    if actual != package.sha256:
        raise OutputError(
            "The stored workbook does not match its recorded hash, so it will not be "
            "uploaded. Regenerate the package."
        )

    try:
        karbon_document_id = karbon.upload_document(
            package.work_item_ref, package.filename, data, XLSX_CONTENT_TYPE
        )
    except KarbonUploadUnsupported as exc:
        package.upload_state = UploadState.UNSUPPORTED
        package.upload_error = str(exc)[:4000]
        _audit_upload_failure(db, package, actor, str(exc), unsupported=True)
        db.flush()
        raise OutputError(str(exc)) from exc
    except KarbonError as exc:
        package.upload_state = UploadState.FAILED
        package.upload_error = str(exc)[:4000]
        _audit_upload_failure(db, package, actor, str(exc))
        db.flush()
        raise OutputError(f"The upload failed: {exc}") from exc

    package.upload_state = UploadState.UPLOADED
    package.karbon_document_id = karbon_document_id
    package.uploaded_at = datetime.now(UTC)
    package.uploaded_by_id = actor.id if actor else None
    package.upload_error = ""

    write_audit_event(
        db,
        action=AuditAction.OUTPUT_UPLOADED,
        actor=actor,
        actor_email="" if actor else "system",
        target_type="output_package",
        target_id=package.id,
        summary=(
            f"Uploaded {package.filename!r} to Karbon work item {package.work_item_ref}"
        ),
        detail={
            "run_id": package.run_id,
            "work_item_ref": package.work_item_ref,
            "karbon_document_id": karbon_document_id,
            "sha256": package.sha256,
        },
    )
    db.flush()
    return package


def _audit_upload_failure(
    db: Session,
    package: OutputPackage,
    actor: User | None,
    message: str,
    *,
    unsupported: bool = False,
) -> None:
    write_audit_event(
        db,
        action=AuditAction.OUTPUT_UPLOAD_FAILED,
        actor=actor,
        actor_email="" if actor else "system",
        target_type="output_package",
        target_id=package.id,
        summary=(
            f"Karbon upload {'is unsupported' if unsupported else 'failed'} for "
            f"run {package.run_id}"
        ),
        detail={
            "run_id": package.run_id,
            "work_item_ref": package.work_item_ref,
            "unsupported": unsupported,
            "error": message[:500],
        },
    )


def generate_and_maybe_upload(
    db: Session,
    run: BookkeepingRun,
    *,
    actor: User | None = None,
    karbon: KarbonClient | None = None,
) -> tuple[OutputPackage, list[str]]:
    """Package a finished run, and upload it if — and only if — everything allows.

    Returns the package and the reasons it was held back, empty when it went. This is what
    the worker calls after a run, so the auto-upload path and the held-for-review path are
    the same code with a different answer.
    """
    package = generate_package(db, run, actor=actor)

    reasons = upload_reasons_to_refuse(db, package)
    if reasons:
        logger.info("Package %s held: %s", package.id, " ".join(reasons))
        return package, reasons

    try:
        upload_package(db, package, actor=actor, karbon=karbon)
    except OutputError as exc:
        # The failure is already recorded on the package and in the trail; returning it as
        # a reason keeps one shape for "it did not go" rather than two.
        return package, [str(exc)]

    return package, []
