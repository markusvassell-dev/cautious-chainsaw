"""Deleting stored work, and the record that says it happened.

Spec item 12 and safeguard 9. This is the only code in the system whose job is to destroy
things, so it is built around three rules.

**Preview before execute.** `plan` counts exactly what would go and returns it without
touching anything. Deletion cannot be undone, and an operator acting on a privacy request
should see the size of what they are about to do — "this removes 214 documents, 6 runs and
3 rules" is a different decision from what they may have imagined.

**The record outlives the data.** A `DeletionRecord` and the audit events survive. They
carry counts and a reason, never contents — a record listing what it destroyed would defeat
the deletion, and a deletion with no record cannot be shown to have happened.

**Bytes first, rows second.** The stored object is purged before its metadata row is
tombstoned. If the process dies between the two, the result is a row marked deleted whose
bytes are already gone — recoverable and honest. The other order would leave orphaned bytes
in the store that nothing points at, which is the failure that matters for a privacy
request.

One thing this deliberately does *not* do: remove firm-wide rules. A rule that started as
one client's correction and was then approved for every client is firm policy, and deleting
it would silently change how other clients are booked. They are counted, reported, and
unlinked from the deleted work instead — the operator is told, and can retire them
separately if that is genuinely what the request requires.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.models.audit import AuditAction
from app.models.client_request import ClientRequest
from app.models.deletion import DeletionRecord, DeletionScope
from app.models.document import Document
from app.models.output import OutputPackage
from app.models.prior_year import PriorYearDocument, PriorYearPackage
from app.models.rule import Rule, RuleScope
from app.models.run import AIDecision, BookkeepingRun, JournalEntry, ReviewFlag
from app.models.user import User
from app.models.work_item import WorkItem
from app.storage import get_document_store

logger = logging.getLogger(__name__)


class DeletionError(ValueError):
    """The deletion cannot be carried out as asked."""


@dataclass(slots=True)
class DeletionPlan:
    """What a deletion would remove. Produced without touching anything."""

    scope: DeletionScope
    target: str
    target_label: str

    documents: int = 0
    document_bytes: int = 0
    runs: int = 0
    journal_entries: int = 0
    decisions: int = 0
    flags: int = 0
    outputs: int = 0
    client_requests: int = 0
    rules: int = 0
    # Firm-wide rules traceable to this client, kept unless explicitly asked for.
    firm_wide_rules: list[dict] = field(default_factory=list)
    # Documents already deleted — their bytes are gone, only the tombstone remains.
    already_deleted: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not any(
            (
                self.documents,
                self.runs,
                self.outputs,
                self.client_requests,
                self.rules,
            )
        )

    def as_dict(self) -> dict:
        return {
            "scope": self.scope.value,
            "target": self.target,
            "target_label": self.target_label,
            "documents": self.documents,
            "document_bytes": self.document_bytes,
            "runs": self.runs,
            "journal_entries": self.journal_entries,
            "decisions": self.decisions,
            "flags": self.flags,
            "outputs": self.outputs,
            "client_requests": self.client_requests,
            "rules": self.rules,
            "firm_wide_rules": self.firm_wide_rules,
            "already_deleted": self.already_deleted,
            "notes": self.notes,
            "is_empty": self.is_empty,
        }


def _work_item_refs(db: Session, scope: DeletionScope, target: str) -> list[str]:
    """Which work items a scope covers."""
    if scope is DeletionScope.WORK_ITEM:
        return [target]
    if scope is DeletionScope.CLIENT:
        return [
            item.karbon_key
            for item in db.scalars(select(WorkItem).where(WorkItem.client_ref == target))
        ]
    return []


def _runs_for(db: Session, scope: DeletionScope, target: str) -> list[BookkeepingRun]:
    if scope is DeletionScope.RUN:
        run = db.get(BookkeepingRun, int(target))
        return [run] if run else []
    if scope is DeletionScope.WORK_ITEM:
        return list(
            db.scalars(select(BookkeepingRun).where(BookkeepingRun.work_item_ref == target))
        )
    if scope is DeletionScope.CLIENT:
        return list(
            db.scalars(select(BookkeepingRun).where(BookkeepingRun.client_ref == target))
        )
    return []


def _documents_for(db: Session, scope: DeletionScope, target: str) -> list[Document]:
    if scope is DeletionScope.DOCUMENT:
        document = db.get(Document, int(target))
        return [document] if document else []
    if scope is DeletionScope.WORK_ITEM:
        return list(db.scalars(select(Document).where(Document.work_item_ref == target)))
    if scope is DeletionScope.CLIENT:
        return list(db.scalars(select(Document).where(Document.client_ref == target)))
    # A run's documents belong to its work item, not to the run: deleting one run must not
    # take the source files another run also used.
    return []


def _rules_for(db: Session, scope: DeletionScope, target: str) -> tuple[list[Rule], list[Rule]]:
    """Returns (scoped rules to delete, firm-wide rules to report)."""
    if scope is DeletionScope.DOCUMENT:
        return [], []

    if scope is DeletionScope.CLIENT:
        scoped = list(db.scalars(select(Rule).where(Rule.client_ref == target)))
        run_ids = [run.id for run in _runs_for(db, scope, target)]
    elif scope is DeletionScope.WORK_ITEM:
        scoped = list(db.scalars(select(Rule).where(Rule.work_item_ref == target)))
        run_ids = [run.id for run in _runs_for(db, scope, target)]
    else:  # RUN
        scoped = []
        run_ids = [int(target)]

    firm_wide: list[Rule] = []
    if run_ids:
        firm_wide = list(
            db.scalars(
                select(Rule).where(
                    Rule.scope == RuleScope.FIRM_WIDE,
                    or_(*[Rule.source_run_id == run_id for run_id in run_ids]),
                )
            )
        )
    return scoped, firm_wide


def plan(db: Session, scope: DeletionScope, target: str) -> DeletionPlan:
    """Count what a deletion would remove, without removing anything."""
    if not target:
        raise DeletionError("A deletion needs something to delete.")

    label = target
    if scope is DeletionScope.CLIENT:
        from app.models.client import Client

        client = db.scalar(select(Client).where(Client.client_ref == target))
        label = client.name or target if client else target
    elif scope is DeletionScope.WORK_ITEM:
        work_item = db.scalar(select(WorkItem).where(WorkItem.karbon_key == target))
        label = work_item.title if work_item else target
    elif scope is DeletionScope.RUN:
        if not target.isdigit():
            raise DeletionError("A run is identified by its number.")
        run = db.get(BookkeepingRun, int(target))
        label = f"Run {target}" + (f" — {run.work_item_title}" if run else "")
    elif scope is DeletionScope.DOCUMENT:
        if not target.isdigit():
            raise DeletionError("A document is identified by its number.")
        document = db.get(Document, int(target))
        label = document.filename if document else target

    result = DeletionPlan(scope=scope, target=target, target_label=label)

    documents = _documents_for(db, scope, target)
    for document in documents:
        if document.is_deleted:
            result.already_deleted += 1
            continue
        result.documents += 1
        result.document_bytes += document.size_bytes

    runs = _runs_for(db, scope, target)
    result.runs = len(runs)
    for run in runs:
        result.journal_entries += len(run.journal_entries)
        result.decisions += len(run.decisions)
        result.flags += len(run.flags)

    run_ids = {run.id for run in runs}
    if run_ids:
        result.outputs = len(
            db.scalars(
                select(OutputPackage).where(OutputPackage.run_id.in_(run_ids))
            ).all()
        )

    work_item_refs = _work_item_refs(db, scope, target)
    if work_item_refs:
        result.client_requests = len(
            db.scalars(
                select(ClientRequest).where(ClientRequest.work_item_ref.in_(work_item_refs))
            ).all()
        )

    scoped_rules, firm_wide = _rules_for(db, scope, target)
    result.rules = len(scoped_rules)
    result.firm_wide_rules = [
        {
            "id": rule.id,
            "match_text": rule.match_text,
            "account_name": rule.account_name,
            "status": rule.status.value,
        }
        for rule in firm_wide
    ]

    uploaded = [
        package
        for package in db.scalars(
            select(OutputPackage).where(OutputPackage.run_id.in_(run_ids or {-1}))
        )
        if package.is_uploaded
    ]
    if uploaded:
        result.notes.append(
            f"{len(uploaded)} package(s) were already uploaded to Karbon. Deleting here "
            "removes this system's copy; the file in the client's Karbon Documents tab is "
            "not touched and must be removed there separately."
        )
    if result.firm_wide_rules:
        result.notes.append(
            f"{len(result.firm_wide_rules)} firm-wide rule(s) came from this work but now "
            "apply to every client. They are kept by default — removing them would change "
            "how other clients are booked."
        )
    if result.already_deleted:
        result.notes.append(
            f"{result.already_deleted} document(s) were already deleted; only their "
            "tombstones remain and those are kept."
        )

    return result


def execute(
    db: Session,
    scope: DeletionScope,
    target: str,
    *,
    reason: str,
    actor: User,
    include_firm_wide_rules: bool = False,
) -> DeletionRecord:
    """Carry out a deletion and write the record that says it happened.

    The reason is required and stored. A deletion with no stated reason is
    indistinguishable from an accident, and this is the one action nobody can undo.
    """
    reason = reason.strip()
    if len(reason) < 3:
        raise DeletionError("A deletion needs a reason. It is recorded permanently.")

    proposed = plan(db, scope, target)
    if proposed.is_empty and not proposed.already_deleted:
        raise DeletionError("There is nothing stored for that.")

    warnings: list[str] = []
    store = get_document_store()

    # --- 1. Purge bytes, then tombstone --------------------------------------
    documents_purged = bytes_purged = 0
    for document in _documents_for(db, scope, target):
        if document.is_deleted:
            continue
        try:
            store.delete(document.storage_key)
        except Exception as exc:  # noqa: BLE001 - a failed purge must be reported, not raised
            logger.warning("Could not purge %s: %s", document.storage_key, exc)
            warnings.append(f"The stored file for {document.filename!r} could not be removed.")
            continue

        document.is_deleted = True
        document.deleted_at = datetime.now(UTC)
        document.deleted_by_id = actor.id
        document.deletion_reason = reason[:2000]
        documents_purged += 1
        bytes_purged += document.size_bytes

    # --- 2. Runs and everything they produced --------------------------------
    runs = _runs_for(db, scope, target)
    run_ids = {run.id for run in runs}
    entries = decisions = flags = outputs = 0

    if run_ids:
        outputs = len(
            db.scalars(select(OutputPackage).where(OutputPackage.run_id.in_(run_ids))).all()
        )
        entries = len(
            db.scalars(select(JournalEntry).where(JournalEntry.run_id.in_(run_ids))).all()
        )
        decisions = len(
            db.scalars(select(AIDecision).where(AIDecision.run_id.in_(run_ids))).all()
        )
        flags = len(db.scalars(select(ReviewFlag).where(ReviewFlag.run_id.in_(run_ids))).all())

        # Output packages point at generated documents; purge those bytes too.
        for package in db.scalars(
            select(OutputPackage).where(OutputPackage.run_id.in_(run_ids))
        ):
            document = package.document
            if document is not None and not document.is_deleted:
                try:
                    store.delete(document.storage_key)
                    document.is_deleted = True
                    document.deleted_at = datetime.now(UTC)
                    document.deleted_by_id = actor.id
                    document.deletion_reason = reason[:2000]
                    documents_purged += 1
                    bytes_purged += document.size_bytes
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Could not purge output %s: %s", document.storage_key, exc)
                    warnings.append(
                        f"The generated package {document.filename!r} could not be removed."
                    )
            db.delete(package)

        for run in runs:
            # Entries, decisions and flags cascade from the run.
            db.delete(run)

    # --- 3. Client requests --------------------------------------------------
    requests_deleted = 0
    work_item_refs = _work_item_refs(db, scope, target)
    if work_item_refs:
        for request in db.scalars(
            select(ClientRequest).where(ClientRequest.work_item_ref.in_(work_item_refs))
        ):
            db.delete(request)
            requests_deleted += 1

    # --- 4. Learning examples ------------------------------------------------
    scoped_rules, firm_wide = _rules_for(db, scope, target)
    rules_deleted = 0
    for rule in scoped_rules:
        db.delete(rule)
        rules_deleted += 1

    rules_retained = 0
    for rule in firm_wide:
        if include_firm_wide_rules:
            db.delete(rule)
            rules_deleted += 1
            continue
        # Kept, but no longer pointing at work that no longer exists.
        rule.source_run_id = None
        rule.source_flag_id = None
        rule.source_entry_id = None
        rules_retained += 1

    # --- 5. Prior-year package membership ------------------------------------
    if scope is DeletionScope.CLIENT:
        for package in db.scalars(
            select(PriorYearPackage).where(PriorYearPackage.client_ref == target)
        ):
            db.delete(package)
    elif work_item_refs:
        # Membership rows pointing at documents whose bytes are gone.
        for membership in db.scalars(
            select(PriorYearDocument).join(Document).where(
                Document.work_item_ref.in_(work_item_refs)
            )
        ):
            db.delete(membership)

    # --- 6. The record that survives -----------------------------------------
    record = DeletionRecord(
        scope=scope,
        target=target,
        target_label=proposed.target_label,
        reason=reason[:4000],
        documents_purged=documents_purged,
        bytes_purged=bytes_purged,
        runs_deleted=len(runs),
        journal_entries_deleted=entries,
        decisions_deleted=decisions,
        flags_deleted=flags,
        outputs_deleted=outputs,
        client_requests_deleted=requests_deleted,
        rules_deleted=rules_deleted,
        rules_retained=rules_retained,
        warnings=warnings,
        requested_by_id=actor.id,
        requested_by_email=actor.email,
    )
    db.add(record)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.DATA_DELETED,
        actor=actor,
        target_type="deletion",
        target_id=record.id,
        summary=(
            f"{actor.email} deleted stored work for {scope.value} {proposed.target_label!r}"
        ),
        # Counts and a reason. Never contents — that would defeat the deletion.
        detail={
            "scope": scope.value,
            "target": target,
            "reason": reason[:500],
            "documents_purged": documents_purged,
            "bytes_purged": bytes_purged,
            "runs_deleted": len(runs),
            "outputs_deleted": outputs,
            "rules_deleted": rules_deleted,
            "rules_retained": rules_retained,
            "warnings": warnings,
        },
    )
    return record
