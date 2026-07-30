"""Background tasks.

Phase 1 scope only. Each later phase adds tasks here:
  Phase 2 — poll or receive Karbon document events, ingest files
  Phase 4 — run the AI bookkeeping engine for a work item (built)
  Phase 5 — generate the Excel package and run validation (built)
  Phase 6 — batch missing-information emails after the quiet period
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from app.core.audit import write_audit_event
from app.db import SessionLocal
from app.models.audit import AuditAction
from worker.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="worker.tasks.heartbeat")
def heartbeat() -> dict[str, str]:
    """Prove the worker is alive and can reach the database.

    Writes an audit event so liveness is visible in the same trail as everything else,
    rather than only in logs that scroll away.
    """
    now = datetime.now(UTC)
    with SessionLocal() as db:
        write_audit_event(
            db,
            action=AuditAction.WORKER_HEARTBEAT,
            actor_email="system",
            target_type="worker",
            target_id="heartbeat",
            summary="Worker heartbeat",
            detail={"at": now.isoformat()},
            commit=True,
        )
    logger.info("Heartbeat at %s", now.isoformat())
    return {"status": "ok", "at": now.isoformat()}


@celery_app.task(name="worker.tasks.dispatch_due_client_requests")
def dispatch_due_client_requests() -> dict[str, int]:
    """Send missing-information requests whose quiet period has elapsed.

    Spec item 8: rather than emailing after every upload, requests accumulate for a
    configurable quiet period and then go out as one message. The recipient is the
    responsible employee, who forwards it to the client — this system never emails a
    client directly.
    """
    from app.services.client_requests import dispatch_due_requests

    with SessionLocal() as db:
        sent = dispatch_due_requests(db)
    if sent:
        logger.info("Dispatched %d client request(s) to staff", sent)
    return {"dispatched": sent}


@celery_app.task(name="worker.tasks.sync_karbon")
def sync_karbon() -> dict[str, int]:
    """Discover in-scope Karbon work items and ingest their new documents.

    This is a poll rather than a webhook subscription because Karbon's published events
    do not include document uploads — see app/services/karbon_sync.py. If the capability
    probe finds a document webhook after all, this task stays as the reconciliation
    backstop and the webhook becomes the fast path.
    """
    from app.services.karbon_sync import sync_all

    with SessionLocal() as db:
        return sync_all(db)


@celery_app.task(name="worker.tasks.check_karbon_capabilities")
def check_karbon_capabilities() -> dict[str, object]:
    """Refresh the Karbon capability snapshot and record anything unresolved.

    Runs on demand rather than on a schedule. If a capability the app depends on
    regresses, this puts it in the audit trail instead of surfacing as a mystery failure
    mid-run.
    """
    from app.integrations.karbon import capabilities as karbon_capabilities

    snapshot = karbon_capabilities.get_capabilities(force_refresh=True)
    with SessionLocal() as db:
        write_audit_event(
            db,
            action=AuditAction.KARBON_CAPABILITY_PROBE,
            actor_email="system",
            target_type="integration",
            target_id="karbon",
            summary=(
                f"Karbon capability check: {len(snapshot.blocking)} unresolved"
                if snapshot.configured
                else "Karbon capability check skipped: credentials not configured"
            ),
            detail={"configured": snapshot.configured, "unresolved": snapshot.blocking},
            commit=True,
        )
    return {"configured": snapshot.configured, "unresolved": snapshot.blocking}


@celery_app.task(name="worker.tasks.run_bookkeeping")
def run_bookkeeping(work_item_id: int) -> dict[str, object]:
    """Run the AI bookkeeping engine for one work item.

    A run takes minutes and costs money, so it happens here rather than in a request. The
    task returns a summary; the durable record is the `bookkeeping_runs` row and its audit
    events, which exist whether or not anyone ever reads this return value.
    """
    from app.ai import RunBlocked, start_run
    from app.ai.provider import AIError
    from app.models.work_item import WorkItem

    with SessionLocal() as db:
        work_item = db.get(WorkItem, work_item_id)
        if work_item is None:
            return {"status": "not_found", "work_item_id": work_item_id}
        try:
            outcome = start_run(db, work_item)
        except RunBlocked as exc:
            logger.info("Bookkeeping run blocked for %s: %s", work_item.karbon_key, exc)
            return {"status": "blocked", "reason": str(exc)}
        except AIError as exc:
            logger.error("Bookkeeping run failed for %s: %s", work_item.karbon_key, exc)
            return {"status": "failed", "reason": str(exc)}

        return {
            "status": outcome.run.status.value,
            "run_id": outcome.run.id,
            "entries": outcome.entries,
            "decisions": outcome.decisions,
            "flags": outcome.flags,
            "blocking_flags": outcome.blocking_flags,
        }


@celery_app.task(name="worker.tasks.discover_prior_year")
def discover_prior_year(client_ref: str) -> dict[str, int]:
    """Search Karbon for a client's completed prior-year work items (spec item 5)."""
    from app.services.prior_year import discover_packages

    with SessionLocal() as db:
        packages = discover_packages(db, client_ref)
        return {"packages": len(packages)}


@celery_app.task(name="worker.tasks.package_and_return")
def package_and_return(run_id: int) -> dict[str, object]:
    """Generate a finished run's Excel package and upload it if everything allows.

    The auto-upload path and the held-for-review path are the same call with a different
    answer, so there is one place where "may this go to the client" is decided rather than
    one per caller.
    """
    from app.models.run import BookkeepingRun
    from app.services.outputs import OutputError, generate_and_maybe_upload

    with SessionLocal() as db:
        run = db.get(BookkeepingRun, run_id)
        if run is None:
            return {"status": "not_found", "run_id": run_id}
        try:
            package, reasons = generate_and_maybe_upload(db, run)
        except OutputError as exc:
            logger.info("Could not package run %s: %s", run_id, exc)
            db.rollback()
            return {"status": "blocked", "reason": str(exc)}
        db.commit()

        if reasons:
            logger.info("Package %s held for review: %s", package.id, " ".join(reasons))
        return {
            "status": package.upload_state.value,
            "package_id": package.id,
            "validation_passed": package.validation_passed,
            "held_because": reasons,
        }
