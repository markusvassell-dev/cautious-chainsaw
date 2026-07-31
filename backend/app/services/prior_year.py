"""Finding and choosing a prior-year baseline.

Spec item 5 names the approach: "search the same client's completed prior bookkeeping or
T2/corporate-tax Work items, select the most recent prior-year baseline, and allow an
admin to manually override or pin the correct prior-year package."

Two things about that sentence do most of the work here.

**"Completed."** An in-flight bookkeeping job is not a baseline — half its numbers are
provisional. Only work items whose Karbon status looks finished are mined, and which
statuses count is configurable, because Karbon work statuses are per-tenant text.

**"Allow an admin to override or pin."** A pin is not a preference the system may weigh
against its own guess. `select_baseline` checks for a pinned package first and returns it
without ever consulting recency. If an admin has said "use the 2023 package", a newly
discovered 2024 one must not quietly take over — that is exactly the kind of silent
substitution that makes a firm stop trusting an automation.

Spec item 1 sets the other hard rule: **a trial balance is never required.** Nothing in
this module tests for one. A package of three PDFs and a spreadsheet is a valid baseline;
what makes it usable is that something in it is readable, which is checked and reported
rather than assumed.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.audit import write_audit_event
from app.extraction import extract_document
from app.integrations.karbon.client import KarbonClient, KarbonError
from app.models.audit import AuditAction
from app.models.document import Document, DocumentKind, DocumentSource
from app.models.prior_year import PackageSource, PriorYearDocument, PriorYearPackage
from app.models.user import User
from app.services.karbon_sync import _field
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

# "FY2024", "2024", "2023-24", "2024/25" — enough to label a package usefully. This is a
# label for humans, not a key, so a miss costs nothing.
_YEAR = re.compile(r"(?:FY\s*)?(20\d{2})(?:\s*[/-]\s*(\d{2,4}))?", re.IGNORECASE)


def guess_tax_year(title: str, fallback: str = "") -> str:
    match = _YEAR.search(title or "")
    if not match:
        return fallback
    start, end = match.group(1), match.group(2)
    if end:
        return f"{start}-{end[-2:]}"
    return start


def looks_completed(status: str) -> bool:
    """Whether a Karbon work status means the engagement is finished.

    Karbon lets each tenant name its own statuses, so this is substring matching against
    a configurable list rather than a fixed enum.
    """
    lowered = (status or "").strip().lower()
    if not lowered:
        return False
    return any(
        marker.strip().lower() in lowered
        for marker in get_settings().prior_year_completed_statuses
        if marker.strip()
    )


def looks_like_prior_year_work(title: str, patterns: list[str] | None = None) -> str:
    """Return the matched pattern, or "" — the prior-year equivalent of `match_pattern`.

    Callers with a session pass the runtime patterns so the Settings page governs them;
    the environment default is the fallback for callers that have none.
    """
    if patterns is None:
        patterns = get_settings().prior_year_work_item_patterns
    lowered = (title or "").lower()
    for pattern in patterns:
        candidate = pattern.strip().lower()
        if candidate and candidate in lowered:
            return pattern.strip()
    return ""


def _parse_karbon_datetime(value: str) -> datetime | None:
    if not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def discover_packages(
    db: Session,
    client_ref: str,
    *,
    karbon: KarbonClient | None = None,
    exclude_work_item_ref: str = "",
) -> list[PriorYearPackage]:
    """Search Karbon for this client's completed prior-year work and mirror what it finds.

    Returns the packages that exist for the client afterwards, newest first. Re-running is
    safe: a work item already mirrored updates in place rather than creating a duplicate.
    """
    karbon = karbon or KarbonClient()
    if not karbon.configured:
        logger.info("Karbon is not configured; prior-year discovery skipped.")
        return list_packages(db, client_ref)

    try:
        work_items = karbon.list_work_items()
    except KarbonError as exc:
        logger.warning("Prior-year discovery could not list work items: %s", exc)
        return list_packages(db, client_ref)

    patterns = get_setting(db, "prior_year_work_item_patterns")

    for item in work_items:
        item_client = _field(item, "ClientKey", "ClientId", "ContactKey", "OrganizationKey")
        if item_client != client_ref:
            continue

        work_item_ref = _field(item, "WorkItemKey", "Key", "Id")
        if not work_item_ref or work_item_ref == exclude_work_item_ref:
            # Never treat the engagement we are currently working on as its own baseline.
            continue

        title = _field(item, "Title", "Name", "WorkTitle")
        status = _field(item, "WorkStatus", "Status", "PrimaryStatus")
        if not looks_like_prior_year_work(title, patterns) or not looks_completed(status):
            continue

        existing = db.scalar(
            select(PriorYearPackage).where(
                PriorYearPackage.client_ref == client_ref,
                PriorYearPackage.source_work_item_ref == work_item_ref,
            )
        )
        period_end = _parse_karbon_datetime(
            _field(item, "CompletedDate", "DueDate", "EndDate", "LastModifiedDateTime")
        )

        if existing is not None:
            existing.source_work_item_title = title or existing.source_work_item_title
            existing.period_end = period_end or existing.period_end
            continue

        package = PriorYearPackage(
            client_ref=client_ref,
            label=title or f"Prior-year work item {work_item_ref}",
            tax_year=guess_tax_year(title),
            source=PackageSource.DISCOVERED,
            source_work_item_ref=work_item_ref,
            source_work_item_title=title,
            period_end=period_end,
        )
        db.add(package)
        db.flush()

        ingested = _ingest_package_documents(db, package, karbon)
        write_audit_event(
            db,
            action=AuditAction.PRIOR_YEAR_DISCOVERED,
            actor_email="system",
            target_type="prior_year_package",
            target_id=package.id,
            summary=f"Discovered prior-year package {package.label!r} for {client_ref}",
            detail={
                "work_item_ref": work_item_ref,
                "status": status,
                "documents": ingested,
                "tax_year": package.tax_year,
            },
        )

    db.commit()
    return list_packages(db, client_ref)


def _ingest_package_documents(
    db: Session, package: PriorYearPackage, karbon: KarbonClient
) -> int:
    """Pull the prior work item's documents in as baseline material."""
    settings = get_settings()
    store = get_document_store()
    ingested = 0

    try:
        entries = karbon.list_work_item_documents(package.source_work_item_ref)
    except KarbonError as exc:
        logger.warning("Could not list documents for %s: %s", package.source_work_item_ref, exc)
        return 0

    for entry in entries:
        karbon_document_id = _field(entry, "DocumentKey", "Id", "DocumentId", "FileId")
        filename = _field(entry, "FileName", "Name", "Title", default="untitled")

        document = None
        if karbon_document_id:
            document = db.scalar(
                select(Document).where(
                    Document.karbon_document_id == karbon_document_id,
                    Document.is_deleted.is_(False),
                )
            )

        if document is None:
            download_path = _field(entry, "DownloadUrl", "Url", "ContentUrl", "Href")
            if not download_path:
                continue
            data = karbon.download_document(download_path)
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
                logger.info("Skipping prior-year document %s: %s", filename, exc)
                continue

            import hashlib

            sha256 = hashlib.sha256(data).hexdigest()
            key = build_key(
                sha256,
                client_ref=package.client_ref,
                work_item_ref=package.source_work_item_ref,
                filename=filename,
            )
            try:
                store.put(data, key, content_type)
            except StorageError as exc:
                logger.error("Could not store prior-year document %s: %s", filename, exc)
                continue

            document = Document(
                sha256=sha256,
                storage_key=key,
                filename=filename[:400],
                content_type=content_type,
                size_bytes=len(data),
                source=DocumentSource.KARBON,
                kind=DocumentKind.PRIOR_YEAR_BASELINE,
                client_ref=package.client_ref,
                work_item_ref=package.source_work_item_ref,
                karbon_document_id=karbon_document_id,
                tax_year=package.tax_year,
            )
            db.add(document)
            db.flush()

        if add_document(db, package, document, role="discovered"):
            ingested += 1

    return ingested


def add_document(
    db: Session,
    package: PriorYearPackage,
    document: Document,
    *,
    role: str = "",
    actor: User | None = None,
) -> bool:
    """Attach a document to a package. Returns False if it was already attached."""
    already = db.scalar(
        select(PriorYearDocument).where(
            PriorYearDocument.package_id == package.id,
            PriorYearDocument.document_id == document.id,
        )
    )
    if already is not None:
        return False

    db.add(PriorYearDocument(package_id=package.id, document_id=document.id, role=role))
    # A document in a baseline package is baseline material by definition, whatever it
    # was labelled when it arrived.
    document.kind = DocumentKind.PRIOR_YEAR_BASELINE
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.PRIOR_YEAR_DOCUMENT_ADDED,
        actor=actor,
        actor_email="system" if actor is None else "",
        target_type="prior_year_package",
        target_id=package.id,
        summary=f"Added {document.filename!r} to prior-year package {package.label!r}",
        detail={"document_id": document.id, "role": role},
    )
    return True


def list_packages(db: Session, client_ref: str) -> list[PriorYearPackage]:
    """Every package for a client, most recent first.

    Ordering is by period end when Karbon gave one, falling back to creation time. A
    manually uploaded package with no period end therefore sorts by when someone bothered
    to assemble it, which is the best available signal.
    """
    packages = list(
        db.scalars(
            select(PriorYearPackage).where(PriorYearPackage.client_ref == client_ref)
        )
    )
    return sorted(packages, key=_recency_key, reverse=True)


def _recency_key(package: PriorYearPackage) -> tuple[int, datetime]:
    if package.period_end is not None:
        return (1, package.period_end)
    created = package.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (0, created)


def select_baseline(
    db: Session, client_ref: str
) -> tuple[PriorYearPackage | None, str]:
    """Choose the baseline for a run. Returns the package and why it was chosen.

    The reason is stored on the run, because "why did it book it that way?" is a question
    that gets asked months later by someone who was not there.
    """
    packages = list_packages(db, client_ref)
    if not packages:
        return None, "No prior-year package exists for this client."

    for package in packages:
        if package.is_pinned:
            return package, f"Pinned by an administrator: {package.label!r}."

    chosen = packages[0]
    if chosen.period_end is not None:
        return chosen, (
            f"Most recent completed prior-year work: {chosen.label!r} "
            f"(period ending {chosen.period_end.date().isoformat()})."
        )
    return chosen, f"Most recently added prior-year package: {chosen.label!r}."


def pin_package(
    db: Session, package: PriorYearPackage, actor: User, *, pinned: bool = True
) -> PriorYearPackage:
    """Pin or unpin. Pinning clears any other pin for the same client.

    Two pinned packages would make baseline selection depend on row order, which is a bug
    waiting for the worst possible moment.
    """
    if pinned:
        for other in db.scalars(
            select(PriorYearPackage).where(
                PriorYearPackage.client_ref == package.client_ref,
                PriorYearPackage.is_pinned.is_(True),
                PriorYearPackage.id != package.id,
            )
        ):
            other.is_pinned = False
            other.pinned_by_id = None
            other.pinned_at = None

    package.is_pinned = pinned
    package.pinned_by_id = actor.id if pinned else None
    package.pinned_at = datetime.now(UTC) if pinned else None

    write_audit_event(
        db,
        action=AuditAction.PRIOR_YEAR_PINNED if pinned else AuditAction.PRIOR_YEAR_UNPINNED,
        actor=actor,
        target_type="prior_year_package",
        target_id=package.id,
        summary=(
            f"{'Pinned' if pinned else 'Unpinned'} prior-year package {package.label!r} "
            f"for {package.client_ref}"
        ),
        detail={"client_ref": package.client_ref, "tax_year": package.tax_year},
    )
    db.flush()
    return package


def package_readiness(db: Session, package: PriorYearPackage) -> dict[str, Any]:
    """How usable this baseline actually is.

    Spec item 1 forbids requiring a trial balance, so this does not check for one. What it
    does check is whether *anything* in the package can be read — a baseline of four
    scanned PDFs is a baseline in name only, and the person choosing it should find that
    out now rather than from a run that produced nothing.
    """
    readable = unreadable = 0
    problems: list[str] = []

    for membership in package.documents:
        document = membership.document
        if document is None or document.is_deleted:
            unreadable += 1
            problems.append(f"{'A document' if document is None else document.filename}: deleted")
            continue
        content = extract_document(document)
        if content.readable:
            readable += 1
        else:
            unreadable += 1
            problems.append(f"{document.filename}: {content.reason}")

    return {
        "document_count": len(package.documents),
        "readable": readable,
        "unreadable": unreadable,
        "usable": readable > 0,
        "problems": problems[:20],
    }
